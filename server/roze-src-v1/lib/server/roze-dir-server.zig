const builtin = @import("builtin");

const std = @import("std");
const mem = std.mem;
const process = std.process;
const assert = std.debug.assert;
const Allocator = std.mem.Allocator;

const roze = @import("roze");
const Io = roze.Io;
const Maybe = roze.Maybe;
const Ip4Address = roze.Io.Ip4Address;

const default_listen_address = "127.0.0.1:30002";
const default_listen_backlog: u31 = 64;
const default_concurrency: u32 = 1024;
const default_server_id: u32 = 517;
const default_world_id: u32 = 976;
const default_server_name = "Roze Private Server";
const default_scene_server_address = "127.0.0.1:30003";
const default_branch = "1.0.1.6";

const log = std.log.scoped(.@"roze-dir-server");

pub const std_options: std.Options = .{
    .logFn = Io.std_log.logFn,
};

const Option = enum {
    @"--help",
    @"--listen-address",
    @"--listen-backlog",
    @"--concurrency",
    @"--server-id",
    @"--world-id",
    @"--server-name",
    @"--scene-server-address",
    @"--default-branch",
};

fn usage() noreturn {
    Io.File.Preopen.stdout.writeAllBlocking(std.fmt.comptimePrint(
        \\Usage: roze-dir-server [options]
        \\
        \\Options:
        \\  --help                  Print this help and exit
        \\  --listen-address        The address to listen on via TCP; default is {q}
        \\  --listen-backlog        The kernel backlog size for the listening socket; default is {d}
        \\  --concurrency           The amount of connections allowed to be processed concurrently; default is {d}
        \\  --server-id             The identifier of the server communicated to the clients; default is {d}
        \\  --world-id              The identifier of the logical world communicated to the clients; default is {d}
        \\  --server-name           The display name of the server; default is {q}
        \\  --scene-server-address  The outer scene server address; default is {q}
        \\  --default-branch        Default branch when none is present in path/query; default is {q}
        \\
    ,
        .{
            default_listen_address,
            default_listen_backlog,
            default_concurrency,
            default_server_id,
            default_world_id,
            default_server_name,
            default_scene_server_address,
            default_branch,
        },
    )) catch {};
    process.exit(0);
}

fn fatal(comptime fmt: []const u8, args: anytype) noreturn {
    log.err(fmt, args);
    process.exit(1);
}

pub fn main(init: process.Init.Minimal) !void {
    var arena_instance: std.heap.ArenaAllocator = .init(std.heap.page_allocator);
    defer arena_instance.deinit();
    const arena = arena_instance.allocator();

    var io_instance: Io = undefined;
    try io_instance.init();
    defer io_instance.deinit();
    const io = &io_instance;

    var argv = try init.args.iterateAllocator(arena);
    defer argv.deinit();
    assert(argv.skip());

    var listen_address = comptime Ip4Address.parseLiteral(default_listen_address) catch unreachable;
    var listen_options: Io.ListenOptions = .{
        .reuse_address = true,
        .backlog = default_listen_backlog,
    };
    var concurrency: u32 = default_concurrency;
    var server_options: ServerOptions = .{
        .server_id = default_server_id,
        .world_id = default_world_id,
        .server_name = default_server_name,
        .scene_server_address = comptime Ip4Address.parseLiteral(default_scene_server_address) catch unreachable,
        .default_branch = default_branch,
    };

    while (argv.next()) |arg| {
        const option = std.meta.stringToEnum(Option, arg) orelse {
            log.err("unrecognized argument: {q}", .{arg});
            usage();
        };

        switch (option) {
            .@"--help" => usage(),
            .@"--listen-address" => {
                listen_address = Ip4Address.parseLiteral(argv.next() orelse usage()) catch |err|
                    fatal("bad --listen-address: {t}", .{err});
            },
            .@"--listen-backlog" => {
                listen_options.backlog = std.fmt.parseInt(u31, argv.next() orelse usage(), 10) catch |err|
                    fatal("bad --listen-backlog: {t}", .{err});
            },
            .@"--concurrency" => {
                concurrency = std.fmt.parseInt(u32, argv.next() orelse usage(), 10) catch |err|
                    fatal("bad --concurrency: {t}", .{err});
            },
            .@"--server-id" => {
                server_options.server_id = std.fmt.parseInt(u32, argv.next() orelse usage(), 10) catch |err|
                    fatal("bad --server-id: {t}", .{err});
            },
            .@"--world-id" => {
                server_options.world_id = std.fmt.parseInt(u32, argv.next() orelse usage(), 10) catch |err|
                    fatal("bad --world-id: {t}", .{err});
            },
            .@"--server-name" => {
                server_options.server_name = try arena.dupe(u8, argv.next() orelse usage());
            },
            .@"--scene-server-address" => {
                const literal = argv.next() orelse usage();
                server_options.scene_server_address = Ip4Address.parseLiteral(literal) catch |err|
                    fatal("bad --scene-server-address: {t}", .{err});
            },
            .@"--default-branch" => {
                server_options.default_branch = try arena.dupe(u8, argv.next() orelse usage());
            },
        }
    }

    const connections = try arena.alloc(Connection, concurrency);

    const listening = io.listen(&listen_address, listen_options) catch |err| switch (err) {
        error.AddressInUse => fatal(
            \\the address {f} is already in use
            \\likely cause: another instance of this server is already running
        , .{listen_address}),
        else => |e| return e,
    };
    defer io.closeSocket(&listening.raw);

    for (connections) |*connection| {
        connection.submitAccept(io, &listening);
    }

    log.info("waiting for requests at http://{f} (default_branch={s})", .{ listen_address, server_options.default_branch });

    while (true) {
        try io.wait(std.math.maxInt(u63));

        while (io.nextCompletion()) |storage| {
            const connection: *Connection = @alignCast(@fieldParentPtr("operation", storage));
            switch (storage.completion.result) {
                .tcp_accept => |tcp_accept| {
                    const connected = tcp_accept catch |err| {
                        log.warn("accept failed: {t}", .{err});
                        connection.submitAccept(io, &listening);
                        continue;
                    };

                    connection.socket = connected;
                    connection.state = .start;

                    var maybe: Maybe(Io.Operation.Result) = .{ .ptr_maybe = &storage.completion.result };
                    connection.state = tick(io, &server_options, connection, &maybe) catch |err| {
                        if (err != error.EndOfStream and err != error.ConnectionResetByPeer)
                            log.err("connection tick failed: {t}", .{err});

                        connection.closeAndSubmitAccept(io, &listening);
                        continue;
                    };
                },
                else => {
                    var maybe: Maybe(Io.Operation.Result) = .{ .ptr_maybe = &storage.completion.result };
                    connection.state = tick(io, &server_options, connection, &maybe) catch |err| {
                        if (err != error.EndOfStream and err != error.ConnectionResetByPeer)
                            log.err("connection tick failed: {t}", .{err});

                        connection.closeAndSubmitAccept(io, &listening);
                        continue;
                    };
                },
            }
        }
    }
}

fn tick(
    io: *Io,
    options: *const ServerOptions,
    connection: *Connection,
    io_result_maybe: *Maybe(Io.Operation.Result),
) !Connection.State {
    state: switch (connection.state) {
        .start => {
            _ = io_result_maybe.take();

            connection.read_buffer_end = 0;
            connection.read_buffer_seek = 0;
            connection.write_buffer_end = 0;
            connection.write_buffer_seek = 0;

            continue :state .reading_head;
        },
        .reading_head => {
            if (io_result_maybe.take()) |io_result| {
                assert(io_result == .tcp_read);

                const read_n = try io_result.tcp_read;
                if (read_n == 0) return error.EndOfStream;

                assert(connection.read_buffer_end + read_n <= connection.read_buffer.len);
                connection.read_buffer_end += read_n;
            }

            const buffered = connection.read_buffer[0..connection.read_buffer_end];
            var cursor = buffered;

            var request_line: roze.http.request.Line = undefined;
            request_line.parse(&cursor) catch |err| switch (err) {
                error.ReadMore => {
                    connection.submitRead(io);
                    return .reading_head;
                },
                else => |e| return e,
            };

            var headers: roze.http.request.Headers = .init;
            headers.parse(&cursor) catch |err| switch (err) {
                error.ReadMore => {
                    connection.submitRead(io);
                    return .reading_head;
                },
                else => |e| return e,
            };

            connection.read_buffer_seek = cursor.ptr - buffered.ptr;

            const content_length = headers.content_length orelse 0;
            if (!mem.eql(u8, request_line.method, "POST") or content_length == 0) {
                continue :state .{ .serve = .{ .request_line = request_line } };
            } else {
                if (content_length > connection.read_buffer.len)
                    return error.StreamTooLong;

                continue :state .{ .reading_body = .{
                    .request_line = request_line,
                    .content_length = content_length,
                } };
            }
        },
        .reading_body => |reading_body| {
            if (io_result_maybe.take()) |io_result| {
                assert(io_result == .tcp_read);

                const read_n = try io_result.tcp_read;
                if (read_n == 0) return error.EndOfStream;

                assert(connection.read_buffer_end + read_n <= connection.read_buffer.len);
                connection.read_buffer_end += read_n;
            }

            if (connection.read_buffer_end - connection.read_buffer_seek < reading_body.content_length) {
                connection.submitRead(io);
                return .{ .reading_body = reading_body };
            }

            connection.read_buffer_seek += reading_body.content_length;
            continue :state .{ .serve = .{ .request_line = reading_body.request_line } };
        },
        .serve => |serve| {
            assert(io_result_maybe.take() == null);

            const path, const query = mem.cutScalar(u8, serve.request_line.target, '?') orelse
                .{ serve.request_line.target, "" };

            if (mem.eql(u8, path, "/__noop")) {
                try connection.respond(200, "OK", "{}");
            } else if (extractServerInfoTarget(path, query, options.default_branch)) |target| {
                var body_buf: [2048]u8 = undefined;
                const json_body = try formatServerInfoJson(&body_buf, options, target.branch, target.tag);
                log.info("served server_info: target={s} -> branch={s} tag={s}", .{
                    serve.request_line.target,
                    target.branch,
                    target.tag,
                });
                try connection.respond(200, "OK", json_body);
            } else {
                log.warn("unhandled dir path: method={s} target={s}", .{ serve.request_line.method, serve.request_line.target });
                try connection.respond(404, "Not Found", "Not Found");
            }

            continue :state .writing_response;
        },
        .writing_response => {
            if (io_result_maybe.take()) |io_result| {
                assert(io_result == .tcp_write);
                const write_n = try io_result.tcp_write;
                connection.write_buffer_seek += write_n;
            }

            if (connection.writeMore(io)) return .writing_response;

            connection.rebaseReadBuffer();
            continue :state .reading_head;
        },
    }
}

pub const ServerInfoTarget = struct {
    branch: []const u8,
    tag: []const u8,
};

pub fn extractServerInfoTarget(
    raw_path: []const u8,
    query: []const u8,
    fallback_branch: []const u8,
) ?ServerInfoTarget {
    const path = mem.trimEnd(u8, raw_path, "/");
    const idx = mem.indexOf(u8, path, "/server_info") orelse return null;
    const after = path[idx + "/server_info".len ..];
    if (after.len != 0 and after[0] != '/') return null;

    const prefix_raw = path[0..idx];
    var prefix = mem.trim(u8, prefix_raw, "/");

    // Strip leading pure-digit ServiceUrlPrefix (e.g. `1526389` from CPPUtil.InsertServicePrefix).
    // Valid branch identifiers contain a dot (e.g. `1.0`, `1.0.1.6`) or letters.
    if (prefix.len > 0) {
        const first_seg, const rem = mem.cutScalar(u8, prefix, '/') orelse .{ prefix, "" };
        if (isPureDigits(first_seg)) {
            prefix = rem;
        }
    }

    var branch: ?[]const u8 = null;
    var tag: ?[]const u8 = null;

    if (prefix.len > 0) {
        if (mem.findScalarLast(u8, prefix, '/')) |last_slash| {
            const head = prefix[0..last_slash];
            const tail = prefix[last_slash + 1 ..];
            if (isKnownBuildTag(tail)) {
                branch = if (head.len > 0 and !isPureDigits(head)) head else null;
                tag = tail;
            } else if (!isPureDigits(prefix)) {
                branch = prefix;
            }
        } else {
            if (isKnownBuildTag(prefix)) {
                tag = prefix;
            } else if (!isPureDigits(prefix)) {
                branch = prefix;
            }
        }
    }

    if (branch == null) branch = findQueryParam(query, "branch") orelse findQueryParam(query, "sBranch");
    if (tag == null) tag = findQueryParam(query, "tag") orelse findQueryParam(query, "sTag");

    return .{
        .branch = sanitizeToken(branch orelse fallback_branch, fallback_branch),
        .tag = sanitizeToken(tag orelse "Release", "Release"),
    };
}

fn isPureDigits(s: []const u8) bool {
    if (s.len == 0) return false;
    for (s) |c| {
        if (c < '0' or c > '9') return false;
    }
    return true;
}

fn isKnownBuildTag(s: []const u8) bool {
    return std.ascii.eqlIgnoreCase(s, "Release") or
        std.ascii.eqlIgnoreCase(s, "Debug") or
        std.ascii.eqlIgnoreCase(s, "Shipping") or
        std.ascii.eqlIgnoreCase(s, "Development") or
        std.ascii.eqlIgnoreCase(s, "Test");
}

fn findQueryParam(query: []const u8, key: []const u8) ?[]const u8 {
    var rest = query;
    while (rest.len > 0) {
        const pair, const next_rest = mem.cutScalar(u8, rest, '&') orelse .{ rest, "" };
        rest = next_rest;
        const k, const v = mem.cutScalar(u8, pair, '=') orelse continue;
        if (mem.eql(u8, k, key) and v.len > 0) return v;
    }
    return null;
}

fn sanitizeToken(s: []const u8, fallback: []const u8) []const u8 {
    if (s.len == 0 or s.len > 128) return fallback;
    for (s) |c| {
        if (c < 0x20 or c > 0x7e or c == '"' or c == '\\') return fallback;
    }
    return s;
}

const Connection = struct {
    const read_buffer_size = 16 * 1024;
    const write_buffer_size = 16 * 1024;

    operation: Io.Operation.Storage,
    accept_buffer: Io.Operation.TcpAccept.Buffer,
    socket: Io.Socket.Connected,
    read_buffer: [read_buffer_size]u8,
    read_buffer_end: usize,
    read_buffer_seek: usize,
    write_buffer: [write_buffer_size]u8,
    write_buffer_seek: usize,
    write_buffer_end: usize,
    state: State,

    const State = union(enum) {
        start,
        reading_head,
        reading_body: struct {
            request_line: roze.http.request.Line,
            content_length: u64,
        },
        serve: struct {
            request_line: roze.http.request.Line,
        },
        writing_response,
    };

    fn submitAccept(connection: *Connection, io: *Io, listening: *const Io.Socket.Listening) void {
        connection.operation = .init(.{ .tcp_accept = .{
            .listening_socket_handle = listening.raw.handle,
            .buffer = &connection.accept_buffer,
        } });

        io.submit(&connection.operation);
    }

    fn closeAndSubmitAccept(connection: *Connection, io: *Io, listening: *const Io.Socket.Listening) void {
        io.closeSocket(&connection.socket.raw);
        connection.submitAccept(io, listening);
    }

    fn submitRead(connection: *Connection, io: *Io) void {
        connection.operation = .init(.{ .tcp_read = .{
            .connected_socket_handle = connection.socket.raw.handle,
            .buffer = connection.read_buffer[connection.read_buffer_end..],
        } });

        io.submit(&connection.operation);
    }

    fn submitWrite(connection: *Connection, io: *Io) void {
        connection.operation = .init(.{ .tcp_write = .{
            .connected_socket_handle = connection.socket.raw.handle,
            .buffer = connection.write_buffer[connection.write_buffer_seek..connection.write_buffer_end],
        } });

        io.submit(&connection.operation);
    }

    /// Returns `true` if another write operation was submitted.
    fn writeMore(connection: *Connection, io: *Io) bool {
        if (connection.write_buffer_seek < connection.write_buffer_end) {
            connection.submitWrite(io);
            return true;
        } else {
            // The buffer is fully drained.
            connection.write_buffer_seek = 0;
            connection.write_buffer_end = 0;
            return false;
        }
    }

    fn rebaseReadBuffer(connection: *Connection) void {
        if (connection.read_buffer_end == connection.read_buffer_seek) {
            connection.read_buffer_end = 0;
            connection.read_buffer_seek = 0;
        } else if (connection.read_buffer_seek != 0) {
            const new_end = connection.read_buffer_end - connection.read_buffer_seek;
            @memmove(
                connection.read_buffer[0..new_end],
                connection.read_buffer[connection.read_buffer_seek..connection.read_buffer_end],
            );

            connection.read_buffer_seek = 0;
            connection.read_buffer_end = new_end;
        }
    }

    fn respond(connection: *Connection, status: u16, phrase: []const u8, data: []const u8) !void {
        connection.write_buffer_seek = 0;
        connection.write_buffer_end = try roze.http.response.putCustomString(
            &connection.write_buffer,
            status,
            phrase,
            data,
        );
    }
};

const ServerOptions = struct {
    server_id: u32,
    world_id: u32,
    server_name: []const u8,
    scene_server_address: Ip4Address,
    default_branch: []const u8,
};

fn formatServerInfoJson(
    buffer: []u8,
    options: *const ServerOptions,
    branch: []const u8,
    tag: []const u8,
) ![]const u8 {
    const addr_fmt: AddressFmt = .{ .indentation = 2, .ip4 = &options.scene_server_address };
    return mem.print(
        buffer,
        \\{{
        \\    "Code": 200,
        \\    "ErrorMsg": "",
        \\    "server_info": [{{
        \\        "id": {d},
        \\        "world_id": {d},
        \\        "name": {q},
        \\        "addr": {f},
        \\        "addrs": [{f}],
        \\        "branch": "{s}",
        \\        "private": 0,
        \\        "tag": "{s}",
        \\        "status": 1
        \\    }}],
        \\    "auth_info": {{
        \\        "phone": "",
        \\        "mail": ""
        \\    }}
        \\}}
    ,
        .{ options.server_id, options.world_id, options.server_name, &addr_fmt, &addr_fmt, branch, tag },
    ) catch error.ResponseTooLong;
}

const AddressFmt = struct {
    indentation: u8,
    ip4: *const Ip4Address,

    pub fn format(af: *const AddressFmt, writer: *std.Io.Writer) std.Io.Writer.Error!void {
        const b = af.ip4.getBytes();

        try writer.writeAll("{\n");
        try writer.splatByteAll(' ', (af.indentation + 1) * 4);
        try writer.print("\"ip\": \"{d}.{d}.{d}.{d}\",\n", .{ b[0], b[1], b[2], b[3] });
        try writer.splatByteAll(' ', (af.indentation + 1) * 4);
        try writer.print("\"port\": {d}\n", .{af.ip4.getPort()});
        try writer.splatByteAll(' ', af.indentation * 4);
        try writer.writeByte('}');
    }
};

test "extractServerInfoTarget wildcard matching and branch echoing" {
    const t1 = extractServerInfoTarget("/0.10/Release/server_info", "", "1.0").?;
    try std.testing.expectEqualSlices(u8, "0.10", t1.branch);
    try std.testing.expectEqualSlices(u8, "Release", t1.tag);

    const t2 = extractServerInfoTarget("/1.0.1/Debug/server_info", "", "1.0").?;
    try std.testing.expectEqualSlices(u8, "1.0.1", t2.branch);
    try std.testing.expectEqualSlices(u8, "Debug", t2.tag);

    const t3 = extractServerInfoTarget("/PC_1.0_official/server_info", "", "1.0").?;
    try std.testing.expectEqualSlices(u8, "PC_1.0_official", t3.branch);
    try std.testing.expectEqualSlices(u8, "Release", t3.tag);

    const t4 = extractServerInfoTarget("/server_info", "branch=1.0_global&tag=Release", "1.0").?;
    try std.testing.expectEqualSlices(u8, "1.0_global", t4.branch);
    try std.testing.expectEqualSlices(u8, "Release", t4.tag);

    const t5 = extractServerInfoTarget("/server_info", "", "1.0.1.6").?;
    try std.testing.expectEqualSlices(u8, "1.0.1.6", t5.branch);
    try std.testing.expectEqualSlices(u8, "Release", t5.tag);

    // ServiceUrlPrefix (CPPUtil.InsertServicePrefix inserts /1526389 after host:port)
    const t6 = extractServerInfoTarget("/1526389/server_info", "", "1.0.1.6").?;
    try std.testing.expectEqualSlices(u8, "1.0.1.6", t6.branch);
    try std.testing.expectEqualSlices(u8, "Release", t6.tag);

    const t7 = extractServerInfoTarget("/1526389/1.0/Release/server_info", "", "1.0.1.6").?;
    try std.testing.expectEqualSlices(u8, "1.0", t7.branch);
    try std.testing.expectEqualSlices(u8, "Release", t7.tag);

    const t8 = extractServerInfoTarget("/1526389/server_info", "sBranch=1.0.1.6&sTag=Release", "1.0").?;
    try std.testing.expectEqualSlices(u8, "1.0.1.6", t8.branch);
    try std.testing.expectEqualSlices(u8, "Release", t8.tag);

    try std.testing.expect(extractServerInfoTarget("/other_endpoint", "", "1.0") == null);
}
