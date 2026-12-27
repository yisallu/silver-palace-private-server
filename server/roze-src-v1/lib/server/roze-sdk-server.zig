const builtin = @import("builtin");

const std = @import("std");
const mem = std.mem;
const Random = std.Random;
const process = std.process;
const assert = std.debug.assert;
const DefaultCsprng = std.Random.DefaultCsprng;

const roze = @import("roze");
const Io = roze.Io;
const Maybe = roze.Maybe;
const Ip4Address = roze.Io.Ip4Address;
const SinglyLinkedListWithTail = roze.SinglyLinkedListWithTail;

pub const std_options: std.Options = .{
    .logFn = Io.std_log.logFn,
};

const default_listen_address = "127.0.0.1:30001";
const default_dir_address = "127.0.0.1:30002";
const default_listen_backlog: u31 = 64;
const default_concurrency: u32 = 1024;
const default_store_size: u32 = 1024;
const default_store_dir = "store";
const default_world_id: u32 = 976;
const default_world_name = "Roze Private Server";
const default_version_res_file = "queryversionres.json";

const ret_buffer_size = 2048;
const ret_base64_buffer_size = std.base64.standard.Encoder.calcSize(ret_buffer_size);

const log = std.log.scoped(.@"roze-sdk-server");

const Option = enum {
    @"--help",
    @"--listen-address",
    @"--dir-address",
    @"--listen-backlog",
    @"--concurrency",
    @"--store-size",
    @"--store-dir",
    @"--world-id",
    @"--world-name",
    @"--version-res",
};

fn usage() noreturn {
    Io.File.Preopen.stdout.writeAllBlocking(std.fmt.comptimePrint(
        \\Usage: roze-sdk-server [options]
        \\
        \\Options:
        \\  --help            Print this help and exit
        \\  --listen-address  The address to listen on via TCP; default is {q}
        \\  --dir-address     The DIR server address advertised in /query_client_url; default is {q}
        \\  --listen-backlog  The kernel backlog size for the listening socket; default is {d}
        \\  --concurrency     The amount of connections allowed to be processed concurrently; default is {d}
        \\  --store-size      The capacity of account storage; default is {d}
        \\  --store-dir       The directory to store persistent data files in; default is {q}
        \\  --world-id        The world ID advertised in /query_client_url; default is {d}
        \\  --world-name      The world name advertised in /query_client_url; default is {q}
        \\  --version-res     Path to queryversionres.json (460KB hotupdate manifest); default is {q}
        \\
    ,
        .{
            default_listen_address,
            default_dir_address,
            default_listen_backlog,
            default_concurrency,
            default_store_size,
            default_store_dir,
            default_world_id,
            default_world_name,
            default_version_res_file,
        },
    )) catch {};
    process.exit(0);
}

const SdkGlobals = struct {
    listen_address: Ip4Address,
    dir_address: Ip4Address,
    world_id: u32,
    world_name: []const u8,
    client_url_http_response: []const u8,
    version_res_http_response: []const u8,
};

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
    var dir_address = comptime Ip4Address.parseLiteral(default_dir_address) catch unreachable;
    var listen_options: Io.ListenOptions = .{
        .reuse_address = true,
        .backlog = default_listen_backlog,
    };
    var concurrency: u32 = default_concurrency;
    var store_size: u32 = default_store_size;
    var store_dir: [:0]const u8 = default_store_dir;
    var world_id: u32 = default_world_id;
    var world_name: []const u8 = default_world_name;
    var version_res_path: ?[:0]const u8 = null;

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
            .@"--dir-address" => {
                dir_address = Ip4Address.parseLiteral(argv.next() orelse usage()) catch |err|
                    fatal("bad --dir-address: {t}", .{err});
            },
            .@"--listen-backlog" => {
                listen_options.backlog = std.fmt.parseInt(u31, argv.next() orelse usage(), 10) catch |err|
                    fatal("bad --listen-backlog: {t}", .{err});
            },
            .@"--concurrency" => {
                concurrency = std.fmt.parseInt(u32, argv.next() orelse usage(), 10) catch |err|
                    fatal("bad --concurrency: {t}", .{err});
            },
            .@"--store-size" => {
                store_size = std.fmt.parseInt(u32, argv.next() orelse usage(), 10) catch |err|
                    fatal("bad --store-size: {t}", .{err});
            },
            .@"--store-dir" => {
                store_dir = try arena.dupeSentinel(u8, argv.next() orelse usage(), 0);
            },
            .@"--world-id" => {
                world_id = std.fmt.parseInt(u32, argv.next() orelse usage(), 10) catch |err|
                    fatal("bad --world-id: {t}", .{err});
            },
            .@"--world-name" => {
                world_name = try arena.dupe(u8, argv.next() orelse usage());
            },
            .@"--version-res" => {
                version_res_path = try arena.dupeSentinel(u8, argv.next() orelse usage(), 0);
            },
        }
    }

    Io.createDirectoryBlocking(store_dir.ptr) catch |err| switch (err) {
        error.PathAlreadyExists => {},
        else => |e| return e,
    };

    var csprng_seed: [DefaultCsprng.secret_seed_length]u8 = undefined;
    try io.randombytes(&csprng_seed);

    var csprng_instance: DefaultCsprng = .init(csprng_seed);
    const csprng = csprng_instance.random();

    var account_storage: roze.he_sdk.Account.Storage = undefined;
    account_storage.init(io, arena, store_size, store_dir) catch |err| switch (err) {
        error.OutOfMemory => fatal(
            \\failed to allocate store of size {d}
            \\likely cause: --store-size is higher than the system can allocate
        , .{store_size}),
        error.MalformedFile => fatal(
            \\failed to read store file
            \\likely cause: the file is corrupted or its format is incompatible (e.g. due to breaking change)
        , .{}),
        error.TooManyAccounts => fatal(
            \\too many accounts in the store file
            \\likely cause: the server was previously running with a higher --store-size value
        , .{}),
        else => |e| return e,
    };
    defer account_storage.deinit(io);

    const client_url_json = try buildClientUrlDiscoveryJson(
        arena,
        &listen_address,
        &dir_address,
        world_id,
        world_name,
    );
    const client_url_http_response = try buildHttp200JsonResponse(arena, client_url_json);

    const version_res_json = try loadVersionResJson(io, arena, store_dir, version_res_path, &listen_address);
    const version_res_http_response = try buildHttp200JsonResponse(arena, version_res_json);
    log.info(
        "prepared /query_client_url (world_id={d}, dir={f}) and /queryversionres ({d} bytes)",
        .{ world_id, dir_address, version_res_json.len },
    );

    const globals: SdkGlobals = .{
        .listen_address = listen_address,
        .dir_address = dir_address,
        .world_id = world_id,
        .world_name = world_name,
        .client_url_http_response = client_url_http_response,
        .version_res_http_response = version_res_http_response,
    };

    const connections = try arena.alloc(Connection, concurrency);

    var listening = io.listen(&listen_address, listen_options) catch |err| switch (err) {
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

    var storage_access_queue: SinglyLinkedListWithTail = .init;

    log.info("waiting for requests at http://{f}", .{listen_address});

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
                    connection.state = tick(io, csprng, &account_storage, &globals, connection, &maybe) catch |err| {
                        assert(err != error.StorageLocked);

                        if (err != error.EndOfStream and err != error.ConnectionResetByPeer)
                            log.err("connection tick failed: {t}", .{err});

                        connection.closeAndSubmitAccept(io, &listening);
                        continue;
                    };
                },
                else => {
                    var maybe: Maybe(Io.Operation.Result) = .{ .ptr_maybe = &storage.completion.result };
                    connection.state = tick(io, csprng, &account_storage, &globals, connection, &maybe) catch |err| switch (err) {
                        error.StorageLocked => {
                            storage_access_queue.append(&connection.storage_access_queue_node);
                            continue;
                        },
                        else => |e| {
                            if (e != error.EndOfStream and e != error.ConnectionResetByPeer)
                                log.err("connection tick failed: {t}", .{e});

                            connection.closeAndSubmitAccept(io, &listening);
                            continue;
                        },
                    };
                },
            }
        }

        while (!account_storage.lock) {
            const node = storage_access_queue.popFirst() orelse break;
            const connection: *Connection = @alignCast(@fieldParentPtr("storage_access_queue_node", node));

            var maybe: Maybe(Io.Operation.Result) = .{ .ptr_maybe = null };
            connection.state = tick(io, csprng, &account_storage, &globals, connection, &maybe) catch |err| {
                assert(err != error.StorageLocked); // See loop condition.

                if (err != error.EndOfStream and err != error.ConnectionResetByPeer)
                    log.err("connection tick failed: {t}", .{err});

                connection.closeAndSubmitAccept(io, &listening);
                continue;
            };
        }
    }
}

fn tick(
    io: *Io,
    csprng: Random,
    account_storage: *roze.he_sdk.Account.Storage,
    globals: *const SdkGlobals,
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
            connection.write_external = null;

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
                continue :state .{ .serve = .{
                    .request_line = request_line,
                    .body = &.{},
                } };
            } else {
                // Keep 1 byte slack so JSON bodies can be sentinel-terminated in-place.
                if (content_length >= connection.read_buffer.len)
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

            const body = connection.read_buffer[connection.read_buffer_seek..][0..reading_body.content_length];
            connection.read_buffer_seek += reading_body.content_length;

            continue :state .{ .serve = .{
                .request_line = reading_body.request_line,
                .body = body,
            } };
        },
        .serve => |serve| {
            assert(io_result_maybe.take() == null);

            const path, const query = mem.cutScalar(u8, serve.request_line.target, '?') orelse
                .{ serve.request_line.target, "" };

            const status = serveRequest(account_storage, csprng, globals, connection, &.{
                .method = serve.request_line.method,
                .path = path,
                .query = query,
                .body = serve.body,
            }) catch |err| switch (err) {
                error.StorageLocked => comptime unreachable, // Storage locks must be reported as `status`.
                else => |e| return e,
            };

            switch (status) {
                .wait_on_storage_lock => {
                    connection.state = .{ .serve = serve }; // Preserve current state.
                    return error.StorageLocked;
                },
                .respond => continue :state .writing_response,
                .save_then_respond => {
                    account_storage.lock = true;
                    connection.save_write_offset = 0;
                    connection.save_vector = account_storage.getSaveVector(&connection.save_header_buffer);

                    continue :state .{ .writing_save_file = .{ .buffers = &connection.save_vector } };
                },
            }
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
        .writing_save_file => |writing_save_file| {
            assert(account_storage.lock);

            var buffers = writing_save_file.buffers;
            if (io_result_maybe.take()) |io_result| {
                assert(io_result == .file_write);
                var write_n = try io_result.file_write;
                connection.save_write_offset += write_n;

                while (write_n >= buffers[0].slice().len) {
                    write_n -= buffers[0].slice().len;
                    buffers = buffers[1..];

                    if (buffers.len == 0) {
                        connection.operation = .init(.{ .file_synchronize = .{
                            .file_handle = account_storage.file.handle,
                        } });
                        io.submit(&connection.operation);

                        return .syncing_save_file;
                    }
                }

                buffers[0].advance(write_n);
            }

            connection.operation = .init(.{ .file_write = .{
                .file_handle = account_storage.file.handle,
                .buffers = buffers,
                .offset = connection.save_write_offset,
            } });
            io.submit(&connection.operation);

            return .{ .writing_save_file = .{ .buffers = buffers } };
        },
        .syncing_save_file => {
            assert(account_storage.lock);

            if (io_result_maybe.take()) |io_result| {
                assert(io_result == .file_synchronize);
                try io_result.file_synchronize;

                account_storage.lock = false;
                continue :state .writing_response;
            }

            return .syncing_save_file;
        },
    }
}

const Connection = struct {
    const read_buffer_size = 32 * 1024;
    const write_buffer_size = 32 * 1024;

    operation: Io.Operation.Storage,
    accept_buffer: Io.Operation.TcpAccept.Buffer,
    socket: Io.Socket.Connected,
    read_buffer: [read_buffer_size]u8,
    read_buffer_end: usize,
    read_buffer_seek: usize,
    write_buffer: [write_buffer_size]u8,
    write_buffer_seek: usize,
    write_buffer_end: usize,
    write_external: ?[]const u8,
    ret_buffer: [ret_buffer_size]u8,
    ret_base64_buffer: [ret_base64_buffer_size]u8,
    save_vector: roze.he_sdk.Account.Storage.SaveVector,
    save_header_buffer: roze.he_sdk.Account.Storage.SaveHeaderBuffer,
    save_write_offset: u64,
    storage_access_queue_node: SinglyLinkedListWithTail.Node,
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
            body: []u8,
        },
        writing_response,
        writing_save_file: struct {
            buffers: []Io.Buffer(.@"const"),
        },
        syncing_save_file,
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
        const active_buf = if (connection.write_external) |ext|
            ext[connection.write_buffer_seek..connection.write_buffer_end]
        else
            connection.write_buffer[connection.write_buffer_seek..connection.write_buffer_end];

        connection.operation = .init(.{ .tcp_write = .{
            .connected_socket_handle = connection.socket.raw.handle,
            .buffer = active_buf,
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
            connection.write_external = null;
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

    fn respondPrebuiltRawHttp(connection: *Connection, raw_http: []const u8) void {
        connection.write_external = raw_http;
        connection.write_buffer_seek = 0;
        connection.write_buffer_end = raw_http.len;
    }

    fn respondString(
        connection: *Connection,
        status: u16,
        phrase: []const u8,
        data: []const u8,
    ) !void {
        connection.write_external = null;
        connection.write_buffer_end = try roze.http.response.putCustomString(
            &connection.write_buffer,
            status,
            phrase,
            data,
        );

        connection.write_buffer_seek = 0;
    }

    fn respondJson(connection: *Connection, comptime Json: type, json: *const Json) !void {
        connection.write_external = null;
        connection.write_buffer_end = try roze.http.response.putJson(&connection.write_buffer, Json, json);
        connection.write_buffer_seek = 0;
    }

    fn respondRetNull(
        connection: *Connection,
        code: i32,
        message: []const u8,
    ) !void {
        try connection.respondJson(roze.he_sdk.AnyResponse, &.{
            .code = code,
            .message = message,
            .ret = null,
        });
    }

    fn respondRetEncrypted(
        connection: *Connection,
        comptime Ret: type,
        ret: *const Ret,
    ) !void {
        const ret_json = mem.print(&connection.ret_buffer, "{f}", .{std.json.fmt(ret, .{})}) catch
            return error.OutOfMemory;

        const ret_encrypted = try roze.he_sdk.crypto.encrypt(&connection.ret_buffer, ret_json.len);
        const ret_encoded_length = std.base64.standard.Encoder.calcSize(ret_encrypted.len);
        if (ret_encoded_length > connection.ret_base64_buffer.len)
            return error.OutOfMemory;

        const ret_encoded = std.base64.standard.Encoder.encode(
            connection.ret_base64_buffer[0..ret_encoded_length],
            ret_encrypted,
        );

        try connection.respondJson(roze.he_sdk.AnyResponse, &.{
            .code = 0,
            .message = "",
            .ret = ret_encoded,
        });
    }
};

const Request = struct {
    const V2Path = enum {
        @"/api/safeLogin",
        @"/api/historicalSafeLogin",
        @"/api/risk/checkAccount",
        @"/api/passport/relations",
        @"/api/fetchCurrentToken",
    };

    method: []const u8,
    path: []const u8,
    query: []const u8,
    body: []u8,
};

const ServeRequestStatus = enum {
    wait_on_storage_lock,
    respond,
    save_then_respond,
};

pub const PlainRouteKind = enum {
    noop,
    client_url_discovery,
    query_version_res,
    notice,
    gacha,
    cdn,
};

pub fn classifyPlainRoute(raw_path: []const u8) ?PlainRouteKind {
    const path = if (raw_path.len > 1) mem.trimEnd(u8, raw_path, "/") else raw_path;

    if (mem.eql(u8, path, "/__noop") or mem.startsWith(u8, path, "/__noop/") or mem.indexOf(u8, path, "/__noop") != null)
        return .noop;

    if (mem.eql(u8, path, "/global_auth") or
        mem.endsWith(u8, path, "/global_auth") or
        mem.eql(u8, path, "/cn_auth") or
        mem.endsWith(u8, path, "/cn_auth") or
        mem.eql(u8, path, "/query_client_url") or
        mem.endsWith(u8, path, "/query_client_url"))
    {
        return .client_url_discovery;
    }

    if (mem.eql(u8, path, "/queryversionres") or
        mem.endsWith(u8, path, "/queryversionres"))
    {
        return .query_version_res;
    }

    if (mem.indexOf(u8, path, "/notice") != null)
        return .notice;

    if (mem.indexOf(u8, path, "/gacha") != null)
        return .gacha;

    if (mem.indexOf(u8, path, "/cdn") != null)
        return .cdn;

    return null;
}

fn matchHeSdkV2Path(raw_path: []const u8) ?Request.V2Path {
    if (std.meta.stringToEnum(Request.V2Path, raw_path)) |exact| return exact;
    if (mem.endsWith(u8, raw_path, "/safeLogin")) {
        if (mem.endsWith(u8, raw_path, "/historicalSafeLogin")) return .@"/api/historicalSafeLogin";
        return .@"/api/safeLogin";
    }
    if (mem.endsWith(u8, raw_path, "/historicalSafeLogin")) return .@"/api/historicalSafeLogin";
    if (mem.endsWith(u8, raw_path, "/risk/checkAccount")) return .@"/api/risk/checkAccount";
    if (mem.endsWith(u8, raw_path, "/passport/relations")) return .@"/api/passport/relations";
    if (mem.endsWith(u8, raw_path, "/fetchCurrentToken")) return .@"/api/fetchCurrentToken";
    return null;
}

fn serveRequest(
    account_storage: *roze.he_sdk.Account.Storage,
    csprng: Random,
    globals: *const SdkGlobals,
    connection: *Connection,
    request: *const Request,
) !ServeRequestStatus {
    // 1. Unencrypted telemetry sink, StartupUpdate / ClientUrlBootstrap & HotUpdate manifest routes
    if (classifyPlainRoute(request.path)) |plain_kind| {
        switch (plain_kind) {
            .noop => {
                try connection.respondString(200, "OK", "{}");
                return .respond;
            },
            .client_url_discovery => {
                log.info("served /query_client_url: {s}?{s}", .{ request.path, request.query });
                connection.respondPrebuiltRawHttp(globals.client_url_http_response);
                return .respond;
            },
            .query_version_res => {
                log.info("served /queryversionres ({d} raw HTTP bytes): {s}?{s}", .{
                    globals.version_res_http_response.len,
                    request.path,
                    request.query,
                });
                connection.respondPrebuiltRawHttp(globals.version_res_http_response);
                return .respond;
            },
            .notice => {
                log.info("served notice stub: {s}?{s}", .{ request.path, request.query });
                try connection.respondString(
                    200,
                    "OK",
                    \\{"code":0,"ReqResult":"OK","ErrorCode":0,"Data":[],"data":[],"ret":{"data":[]}}
                );
                return .respond;
            },
            .gacha => {
                log.info("served gacha stub: {s}?{s}", .{ request.path, request.query });
                try connection.respondString(200, "OK",
                    \\{"code":0,"ReqResult":"OK","ErrorCode":0,"data":[]}
                );
                return .respond;
            },
            .cdn => {
                log.info("served cdn stub: {s}?{s}", .{ request.path, request.query });
                try connection.respondString(200, "OK", "{}");
                return .respond;
            },
        }
    }

    // 1.5. Direct local private-server login helper (/api/rozeLocalLogin)
    if (mem.eql(u8, request.path, "/api/rozeLocalLogin") or mem.endsWith(u8, request.path, "/rozeLocalLogin")) {
        const default_email = roze.he_sdk.Account.Email.fromSlice("roze@local.dev").?;
        const got_or_created_maybe = account_storage.getOrCreateByEmail(
            csprng,
            default_email,
            "roze_local_password",
        ) catch |err| switch (err) {
            error.StorageLocked => return .wait_on_storage_lock,
            else => |e| {
                log.err("rozeLocalLogin getOrCreateByEmail failed: {t}", .{e});
                try connection.respondString(500, "Internal Server Error", "{\"code\":500}");
                return .respond;
            },
        };
        const got_or_created = got_or_created_maybe orelse {
            try connection.respondString(401, "Unauthorized", "{\"code\":1}");
            return .respond;
        };
        const identified = &got_or_created.identified;
        var uid_fmt: [roze.he_sdk.Account.Uid.print_buffer_size]u8 = undefined;
        const uid = identified.uid.print(&uid_fmt);
        var json_buf: [768]u8 = undefined;
        const body_json = try std.fmt.bufPrint(
            &json_buf,
            \\{{"code":0,"uid":"{s}","sdkUid":"{s}","channelName":"onekey","channelToken":"{s}","heiToken":"{s}","worldId":976,"email":"roze@local.dev"}}
        ,
            .{ uid, uid, &identified.account.token.string, &identified.account.token.string },
        );
        log.info("served /api/rozeLocalLogin -> uid={s}", .{uid});
        try connection.respondString(200, "OK", body_json);
        return if (got_or_created.needs_save) .save_then_respond else .respond;
    }

    // 2. HeSDK v2 AES-192-CBC form=`data=...` routes (also matches /1526389/api/... or /api/v3/... if form-encoded)
    if (matchHeSdkV2Path(request.path)) |v2_path| {
        if (request.body.len == 0 or mem.startsWith(u8, request.body, "data=")) {
            return serveV2Encrypted(account_storage, csprng, connection, request, v2_path);
        }
    }

    // 3. HeSDK v3 / marketing-sub / client-config / game products diagnostic & fallback routes
    if (mem.indexOf(u8, request.path, "/v3/") != null or
        mem.indexOf(u8, request.path, "/apiv3/") != null or
        mem.indexOf(u8, request.path, "/passport-marketing-sub/") != null or
        mem.indexOf(u8, request.path, "/passport/") != null or
        mem.indexOf(u8, request.path, "/risk/") != null)
    {
        const preview_len = @min(request.body.len, 256);
        log.info("v3/ext request: method={s} path={s} query={s} body_len={d} preview={q}", .{
            request.method,
            request.path,
            request.query,
            request.body.len,
            request.body[0..preview_len],
        });

        if (mem.endsWith(u8, request.path, "/client/config")) {
            try connection.respondString(200, "OK",
                \\{"code":0,"message":"success","data":{},"ret":null}
            );
            return .respond;
        }

        try connection.respondString(200, "OK",
            \\{"code":0,"message":"","data":{},"ret":null}
        );
        return .respond;
    }

    const preview_len = @min(request.body.len, 160);
    log.warn("unhandled sdk path: method={s} path={s} query={s} body_preview={q}", .{
        request.method,
        request.path,
        request.query,
        request.body[0..preview_len],
    });
    try connection.respondString(404, "Not Found", "Not Found");
    return .respond;
}

fn serveV2Encrypted(
    account_storage: *roze.he_sdk.Account.Storage,
    csprng: Random,
    connection: *Connection,
    request: *const Request,
    path: Request.V2Path,
) !ServeRequestStatus {
    const body = decryptAndDecode(request.body) catch |err| {
        log.err("bad request {q}: {t}", .{ request.path, err });
        try connection.respondString(400, "Bad Request", "Bad Request");
        return .respond;
    };

    switch (path) {
        .@"/api/safeLogin", .@"/api/historicalSafeLogin" => {
            const param = roze.json.parse(roze.he_sdk.SafeLoginParam, body) catch |err| {
                log.err("safeLogin param parse failed: {t}", .{err});
                try connection.respondString(400, "Bad Request", "Bad Request");
                return .respond;
            };

            const extra = roze.json.parse(roze.he_sdk.SafeLoginParam.Extra, param.extraParams) catch |err| {
                log.err("safeLogin extraParams parse failed: {t}", .{err});
                try connection.respondString(400, "Bad Request", "Bad Request");
                return .respond;
            };

            const email = roze.he_sdk.Account.Email.fromSlice(extra.account) orelse {
                log.debug("invalid email: {s}", .{extra.account});
                try connection.respondRetNull(1, "invalid email specified");
                return .respond;
            };

            const got_or_created_maybe = account_storage.getOrCreateByEmail(
                csprng,
                email,
                extra.password,
            ) catch |err| switch (err) {
                error.StorageLocked => return .wait_on_storage_lock,
                error.TooManyAccounts => {
                    log.warn("too many accounts in storage, rejected creation attempt", .{});
                    try connection.respondString(503, "Service Unavailable", "Service Unavailable");
                    return .respond;
                },
                else => |e| {
                    log.err("getOrCreateByEmail failed: {t}", .{e});
                    try connection.respondString(500, "Internal Server Error", "Internal Server Error");
                    return .respond;
                },
            };

            const got_or_created = got_or_created_maybe orelse {
                try connection.respondRetNull(1, "email or password don't match");
                return .respond;
            };

            const identified = &got_or_created.identified;

            var uid_fmt: [roze.he_sdk.Account.Uid.print_buffer_size]u8 = undefined;
            const uid = identified.uid.print(&uid_fmt);

            try connection.respondRetEncrypted(roze.he_sdk.SafeLoginRet, &.{
                .channelUid = uid,
                .sdkUid = uid,
                .passportId = @backingInt(identified.uid),
                .channelToken = &identified.account.token.string,
                .heiToken = &identified.account.token.string,
                .unionid = extra.account,
                .expireTime = std.math.maxInt(u63),
                .privacyAgreementStatus = 1,
                .subChannelName = "onekey",
            });

            return if (got_or_created.needs_save)
                .save_then_respond
            else
                .respond;
        },
        .@"/api/risk/checkAccount" => {
            try connection.respondRetEncrypted(roze.he_sdk.CheckAccountRet, &.{
                .accountStatus = 1,
                .area = "ASIA",
                .firstBinding = false,
                .matching = true,
            });
            return .respond;
        },
        .@"/api/passport/relations" => {
            try connection.respondRetNull(0, "");
            return .respond;
        },
        .@"/api/fetchCurrentToken" => {
            const param = roze.json.parse(roze.he_sdk.FetchCurrentTokenParam, body) catch |err| {
                log.err("fetchCurrentToken param parse failed: {t}", .{err});
                try connection.respondString(400, "Bad Request", "Bad Request");
                return .respond;
            };

            const token = roze.he_sdk.Account.Token.fromSlice(param.channelToken) orelse {
                try connection.respondRetNull(1, "please log-in again");
                return .respond;
            };

            const identified_maybe = account_storage.getByToken(token) catch |err| switch (err) {
                error.StorageLocked => return .wait_on_storage_lock,
            };

            const identified = identified_maybe orelse {
                try connection.respondRetNull(1, "please log-in again");
                return .respond;
            };

            var uid_fmt: [roze.he_sdk.Account.Uid.print_buffer_size]u8 = undefined;
            const uid = identified.uid.print(&uid_fmt);

            try connection.respondRetEncrypted(roze.he_sdk.FetchCurrentTokenRet, &.{
                .channelUid = uid,
                .sdkUid = uid,
                .passportId = @backingInt(identified.uid),
                .channelToken = &identified.account.token.string,
                .heiToken = &identified.account.token.string,
                .expireTime = std.math.maxInt(u63),
                .type = "cache",
            });

            return .respond;
        },
    }
}

fn decryptAndDecode(body: []u8) ![:0]u8 {
    const percent_encoded = try roze.http.request.formExpectOne(body, "data");
    const base64_encoded = try roze.http.percentDecode(percent_encoded);
    const base64_decoded_length = try std.base64.standard.Decoder.calcSizeForSlice(base64_encoded);

    try std.base64.standard.Decoder.decode(body[0..base64_decoded_length], base64_encoded);
    const decrypted_len = try roze.he_sdk.crypto.decrypt(body[0..base64_decoded_length]);
    assert(body.len > decrypted_len);
    body[decrypted_len] = 0;
    return @ptrCast(body[0..decrypted_len]);
}

fn buildHttp200JsonResponse(arena: mem.Allocator, json_body: []const u8) ![]const u8 {
    return try std.fmt.allocPrint(
        arena,
        "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {d}\r\n\r\n{s}",
        .{ json_body.len, json_body },
    );
}

pub fn buildClientUrlDiscoveryJson(
    arena: mem.Allocator,
    sdk_addr: *const Ip4Address,
    dir_addr: *const Ip4Address,
    world_id: u32,
    world_name: []const u8,
) ![]const u8 {
    const sip = sdk_addr.getBytes();
    const sport = sdk_addr.getPort();
    const dip = dir_addr.getBytes();
    const dport = dir_addr.getPort();

    const region_block = try std.fmt.allocPrint(
        arena,
        \\{{"worlds":[{{"world":{d},"name":{q}}}],"urls":{{"HotUpdateUrl":"http://{d}.{d}.{d}.{d}:{d}/hotupdate","ServerUrl":"http://{d}.{d}.{d}.{d}:{d}/server_info","AnnouncementUrl":"http://{d}.{d}.{d}.{d}:{d}/notice","GachaRecordUrl":"http://{d}.{d}.{d}.{d}:{d}/gacha"}}}}
    ,
        .{
            world_id, world_name,
            sip[0],   sip[1],   sip[2],   sip[3],   sport,
            dip[0],   dip[1],   dip[2],   dip[3],   dport,
            sip[0],   sip[1],   sip[2],   sip[3],   sport,
            sip[0],   sip[1],   sip[2],   sip[3],   sport,
        },
    );

    return try std.fmt.allocPrint(
        arena,
        \\{{"ReqResult":"OK","ErrorCode":0,"Data":{{"area":"ASIA","audit":false,"urls":{{"ASIA":{s},"NA":{s},"EU":{s},"HMT":{s},"CN":{s}}}}}}}
    ,
        .{ region_block, region_block, region_block, region_block, region_block },
    );
}

fn readEntireFile(io: *Io, arena: mem.Allocator, path: [:0]const u8) !?[]u8 {
    const file = Io.File.openBlocking(io, path) catch |err| switch (err) {
        error.FileNotFound => return null,
        else => |e| return e,
    };
    defer file.closeBlocking(io);

    var cap: usize = 512 * 1024;
    var buf = try arena.alloc(u8, cap);
    var offset: usize = 0;
    while (true) {
        if (offset == buf.len) {
            cap *= 2;
            const new_buf = try arena.alloc(u8, cap);
            @memcpy(new_buf[0..offset], buf[0..offset]);
            buf = new_buf;
        }
        const n = try file.readBlocking(io, buf[offset..], @intCast(offset));
        if (n == 0) break;
        offset += n;
    }
    return buf[0..offset];
}

fn loadVersionResJson(
    io: *Io,
    arena: mem.Allocator,
    store_dir: [:0]const u8,
    explicit_path: ?[:0]const u8,
    sdk_addr: *const Ip4Address,
) ![]const u8 {
    if (explicit_path) |p| {
        if (try readEntireFile(io, arena, p)) |content| {
            log.info("loaded queryversionres.json from {s} ({d} bytes)", .{ p, content.len });
            return mem.trim(u8, content, " \t\r\n");
        }
        log.warn("--version-res not found at {s}; trying fallback locations", .{p});
    }

    if (try readEntireFile(io, arena, default_version_res_file)) |content| {
        log.info("loaded queryversionres.json from cwd ({d} bytes)", .{content.len});
        return mem.trim(u8, content, " \t\r\n");
    }

    const store_path = try arena.printSentinel("{s}/{s}", .{ store_dir, default_version_res_file }, 0);
    if (try readEntireFile(io, arena, store_path)) |content| {
        log.info("loaded queryversionres.json from {s} ({d} bytes)", .{ store_path, content.len });
        return mem.trim(u8, content, " \t\r\n");
    }

    const asset_path: [:0]const u8 = "assets/queryversionres.json";
    if (try readEntireFile(io, arena, asset_path)) |content| {
        log.info("loaded queryversionres.json from {s} ({d} bytes)", .{ asset_path, content.len });
        return mem.trim(u8, content, " \t\r\n");
    }

    const sip = sdk_addr.getBytes();
    const sport = sdk_addr.getPort();
    log.warn("queryversionres.json not found on disk; serving fallback minimal 1.0.1.6 manifest", .{});
    return try std.fmt.allocPrint(
        arena,
        \\{{"ReqResult":"OK","ErrorCode":0,"Data":[{{"ver":"1.0.1.6","audit":false,"hot_update":false,"hasPreDownload":false,"addr":"http://{d}.{d}.{d}.{d}:{d}/cdn","fileinfo":[],"zipinfo":[]}}]}}
    ,
        .{ sip[0], sip[1], sip[2], sip[3], sport },
    );
}

test "classifyPlainRoute matches telemetry noop, service prefix 1526389, and SPStartupUpdate endpoints" {
    try std.testing.expectEqual(PlainRouteKind.noop, classifyPlainRoute("/__noop").?);
    try std.testing.expectEqual(PlainRouteKind.noop, classifyPlainRoute("/__noop/event").?);
    try std.testing.expectEqual(PlainRouteKind.client_url_discovery, classifyPlainRoute("/global_auth").?);
    try std.testing.expectEqual(PlainRouteKind.client_url_discovery, classifyPlainRoute("/v1/cn_auth").?);
    try std.testing.expectEqual(PlainRouteKind.client_url_discovery, classifyPlainRoute("/query_client_url").?);
    try std.testing.expectEqual(PlainRouteKind.client_url_discovery, classifyPlainRoute("/1526389/query_client_url").?);
    try std.testing.expectEqual(PlainRouteKind.query_version_res, classifyPlainRoute("/hotupdate/1.0/Release/queryversionres").?);
    try std.testing.expectEqual(PlainRouteKind.query_version_res, classifyPlainRoute("/1526389/hotupdate/queryversionres").?);
    try std.testing.expectEqual(PlainRouteKind.notice, classifyPlainRoute("/1526389/notice").?);
    try std.testing.expectEqual(PlainRouteKind.gacha, classifyPlainRoute("/1526389/gacha").?);
    try std.testing.expectEqual(PlainRouteKind.cdn, classifyPlainRoute("/1526389/cdn/test").?);
    try std.testing.expect(classifyPlainRoute("/api/safeLogin") == null);
    try std.testing.expectEqual(Request.V2Path.@"/api/safeLogin", matchHeSdkV2Path("/1526389/api/safeLogin").?);
}

test "buildClientUrlDiscoveryJson emits exact 1.0.1.6 lt_ClientUrlBootstrap contract" {
    var arena_instance: std.heap.ArenaAllocator = .init(std.testing.allocator);
    defer arena_instance.deinit();
    const sdk_ip = try Ip4Address.parseLiteral("127.0.0.1:30001");
    const dir_ip = try Ip4Address.parseLiteral("127.0.0.1:30002");
    const json_str = try buildClientUrlDiscoveryJson(arena_instance.allocator(), &sdk_ip, &dir_ip, 976, "Roze Private Server");
    try std.testing.expect(mem.indexOf(u8, json_str, "\"ReqResult\":\"OK\"") != null);
    try std.testing.expect(mem.indexOf(u8, json_str, "\"audit\":false") != null);
    try std.testing.expect(mem.indexOf(u8, json_str, "\"world\":976") != null);
    try std.testing.expect(mem.indexOf(u8, json_str, "\"ServerUrl\":\"http://127.0.0.1:30002/server_info\"") != null);
}
