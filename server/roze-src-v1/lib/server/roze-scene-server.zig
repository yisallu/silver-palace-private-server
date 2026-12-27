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
const SinglyLinkedListWithTail = roze.SinglyLinkedListWithTail;

const default_listen_address = "127.0.0.1:30003";
const default_listen_backlog: u31 = 64;
const default_concurrency: u32 = 16;
const default_store_dir = "store";
const default_bind_capacity: u32 = 1024;
const default_world_id: u32 = 976;
const default_pak_keys_file = "pak_keys.json";

const gameplay_root_sub_path = "gameplay";

const log = std.log.scoped(.@"roze-scene-server");

pub const std_options: std.Options = .{
    .logFn = Io.std_log.logFn,
};

const Option = enum {
    @"--help",
    @"--listen-address",
    @"--listen-backlog",
    @"--concurrency",
    @"--store-dir",
    @"--bind-capacity",
    @"--world-id",
    @"--pak-keys",
};

fn usage() noreturn {
    Io.File.Preopen.stdout.writeAllBlocking(std.fmt.comptimePrint(
        \\Usage: roze-scene-server [options]
        \\
        \\Options:
        \\  --help               Print this help and exit
        \\  --listen-address     The address to listen on via TCP; default is {q}
        \\  --listen-backlog     The kernel backlog size for the listening socket; default is {d}
        \\  --concurrency        The amount of connections allowed to be processed concurrently; default is {d}
        \\  --store-dir          The directory to store persistent data files in; default is {q}
        \\  --bind-capacity      The capacity of account-to-uid map; default is {d}
        \\  --world-id           The world ID returned in SC_Account_Login; default is {d}
        \\  --pak-keys           Optional JSON file containing PakKey array for CS_PAK_KEY_QUERY; default is {q}
        \\
    , .{
        default_listen_address,
        default_listen_backlog,
        default_concurrency,
        default_store_dir,
        default_bind_capacity,
        default_world_id,
        default_pak_keys_file,
    })) catch {};
    process.exit(0);
}

fn fatal(comptime fmt: []const u8, args: anytype) noreturn {
    log.err(fmt, args);
    process.exit(1);
}

const Globals = struct {
    asset_index: *const roze.assets.Index,
    gameplay_dir: []const u8,
    sdk_bind: *roze.he_sdk.Bind,
    world_id: u32,
    pak_keys: []const roze.protobuf.gen.PakKey,
};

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
    var concurrency = default_concurrency;
    var store_dir: [:0]const u8 = default_store_dir;
    var bind_capacity: u32 = default_bind_capacity;
    var world_id: u32 = default_world_id;
    var pak_keys_path: ?[:0]const u8 = null;

    while (argv.next()) |arg| {
        const option = std.meta.stringToEnum(Option, arg) orelse {
            log.err("unrecognized argument: {s}", .{arg});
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
            .@"--store-dir" => {
                store_dir = try arena.dupeSentinel(u8, argv.next() orelse usage(), 0);
            },
            .@"--bind-capacity" => {
                bind_capacity = std.fmt.parseInt(u32, argv.next() orelse usage(), 10) catch |err|
                    fatal("bad --bind-capacity: {t}", .{err});
            },
            .@"--world-id" => {
                world_id = std.fmt.parseInt(u32, argv.next() orelse usage(), 10) catch |err|
                    fatal("bad --world-id: {t}", .{err});
            },
            .@"--pak-keys" => {
                pak_keys_path = try arena.dupeSentinel(u8, argv.next() orelse usage(), 0);
            },
        }
    }

    Io.createDirectoryBlocking(store_dir) catch |err| switch (err) {
        error.PathAlreadyExists => {},
        else => |e| return e,
    };

    const gameplay_dir = try arena.printSentinel("{s}/{s}", .{ store_dir, gameplay_root_sub_path }, 0);
    Io.createDirectoryBlocking(gameplay_dir) catch |err| switch (err) {
        error.PathAlreadyExists => {},
        else => |e| return e,
    };
    roze.ext_save.init(gameplay_dir);

    var asset_index: roze.assets.Index = undefined;
    try asset_index.init(arena);

    var sdk_bind = roze.he_sdk.Bind.init(io, arena, store_dir, bind_capacity) catch |err| switch (err) {
        error.OutOfMemory => fatal(
            \\failed to allocate account bind storage with capacity {d}
            \\likely cause: --bind-capacity is higher than the system can process
        , .{bind_capacity}),
        error.MalformedFile => fatal(
            \\failed to read account bind file
            \\likely cause: the file is corrupted or its format is incompatible (e.g. due to breaking change)
        , .{}),
        error.TooManyAccounts => fatal(
            \\too many accounts in the account bind file
            \\likely cause: the server was previously running with a higher --bind-capacity value
        , .{}),
        else => |e| return e,
    };

    const clients = arena.alloc(Client, concurrency) catch |err| switch (err) {
        error.OutOfMemory => fatal(
            \\couldn't allocate memory for {d} clients
            \\likely cause: --concurrency is higher than the system can process
        , .{concurrency}),
    };

    const pak_keys = try loadPakKeysOptional(io, arena, store_dir, pak_keys_path);
    log.info("configured world_id={d}, loaded {d} pak keys", .{ world_id, pak_keys.len });

    const globals: Globals = .{
        .asset_index = &asset_index,
        .gameplay_dir = gameplay_dir,
        .sdk_bind = &sdk_bind,
        .world_id = world_id,
        .pak_keys = pak_keys,
    };

    const listening = io.listen(&listen_address, listen_options) catch |err| switch (err) {
        error.AddressInUse => fatal(
            \\the address {f} is already in use
            \\likely cause: another instance of this server is already running
        , .{listen_address}),
        else => |e| return e,
    };
    defer io.closeSocket(&listening.raw);

    for (clients) |*client|
        client.submitAccept(io, &listening);

    var sdk_bind_access_queue: SinglyLinkedListWithTail = .init;

    log.info("waiting for clients at tcp://{f}", .{listen_address});

    while (true) {
        try io.wait(std.math.maxInt(u63));

        while (io.nextCompletion()) |storage| {
            const client: *Client = @alignCast(@fieldParentPtr("operation", storage));
            switch (storage.completion.result) {
                .tcp_accept => |tcp_accept| {
                    const connected = tcp_accept catch |err| {
                        log.warn("accept failed: {t}", .{err});
                        client.submitAccept(io, &listening);
                        continue;
                    };

                    log.info("new connection from {f}", .{connected.raw.address});

                    client.state = .start;
                    client.connected_socket = connected;

                    var maybe: Maybe(Io.Operation.Result) = .{ .ptr_maybe = &storage.completion.result };
                    client.state = tick(io, &globals, client, &maybe) catch |err| {
                        assert(err != error.StoreLocked);

                        log.err("client tick failed: {t}", .{err});
                        client.closeAndSubmitAccept(io, &listening);
                        continue;
                    };
                },
                else => |result| {
                    var maybe: Maybe(Io.Operation.Result) = .{ .ptr_maybe = &result };
                    client.state = tick(io, &globals, client, &maybe) catch |err| switch (err) {
                        error.StoreLocked => {
                            sdk_bind_access_queue.append(&client.queue_node);
                            continue;
                        },
                        else => |e| {
                            if (e != error.EndOfStream and e != error.ConnectionResetByPeer)
                                log.err("client tick failed: {t}", .{err});

                            client.closeAndSubmitAccept(io, &listening);
                            continue;
                        },
                    };
                },
            }
        }

        while (!globals.sdk_bind.lock) {
            const node = sdk_bind_access_queue.popFirst() orelse break;
            const client: *Client = @alignCast(@fieldParentPtr("queue_node", node));

            var maybe: Maybe(Io.Operation.Result) = .{ .ptr_maybe = null };
            client.state = tick(io, &globals, client, &maybe) catch |err| {
                assert(err != error.StorageLocked); // See loop condition.

                if (err != error.EndOfStream and err != error.ConnectionResetByPeer)
                    log.err("client tick failed: {t}", .{err});

                client.closeAndSubmitAccept(io, &listening);
                continue;
            };
        }
    }
}

const Client = struct {
    const read_buffer_size: usize = 128 * 1024;
    const write_buffer_size: usize = 512 * 1024;
    const state_path_buffer_size: usize = 1024;

    comptime {
        // Must fit at least `message_size_max` and `Header`.
        // The buffers are used as is, without rebasing until messages are processed.

        assert(read_buffer_size >= roze.net.message_size_max + roze.net.Header.size);
        assert(write_buffer_size >= roze.net.message_size_max + roze.net.Header.size);
    }

    state: State,
    send_seq: u32,
    role_id: u64,
    connected_socket: Io.Socket.Connected,
    operation: Io.Operation.Storage,
    accept_buffer: Io.Operation.TcpAccept.Buffer,
    read_buffer: [read_buffer_size]u8,
    read_buffer_seek: usize,
    read_buffer_end: usize,
    write_buffer: [write_buffer_size]u8,
    write_buffer_seek: usize,
    write_buffer_end: usize,
    queue_node: SinglyLinkedListWithTail.Node,
    sdk_bind_save_vec_buffer: roze.he_sdk.Bind.SaveVector,
    sdk_bind_save_header_buffer: roze.he_sdk.Bind.SaveHeaderBuffer,
    // active while `writing_sdk_bind`, `writing_gameplay_state_file`, `reading_gameplay_state_file`
    file_rw: struct {
        kind: enum { read, write },
        handle: Io.File.Handle,
        /// Used for both reading and writing. Cast as needed.
        buffers: []Io.Buffer(.@"var"),
        offset: u64,
    },
    gameplay_state_file: Io.File.Optional,
    // initialized by `start_loading_gameplay_state`
    gameplay_state_path_buffer: [state_path_buffer_size]u8,
    gameplay_state_path: [:0]const u8, // points to `gameplay_state_path_buffer`
    gameplay: roze.Gameplay,
    gameplay_header: roze.Gameplay.Header,
    // Used for both reading and writing. Cast as needed.
    gameplay_vec: roze.Gameplay.StateVector(.@"var"),

    const State = enum {
        start,
        sending_set_mode,
        waiting_login,
        writing_sdk_bind,
        syncing_sdk_bind,
        start_loading_gameplay_state,
        opening_gameplay_state_file,
        creating_gameplay_state_file,
        reading_gameplay_state_file,
        start_saving_gameplay_state,
        writing_gameplay_state_file,
        syncing_gameplay_state_file,
        reading_messages,
        sending_messages,
    };

    fn submitAccept(client: *Client, io: *Io, listening: *const Io.Socket.Listening) void {
        client.operation = .init(.{ .tcp_accept = .{
            .listening_socket_handle = listening.raw.handle,
            .buffer = &client.accept_buffer,
        } });
        io.submit(&client.operation);
    }

    fn closeAndSubmitAccept(client: *Client, io: *Io, listening: *const Io.Socket.Listening) void {
        log.info("connection from {f} closed", .{client.connected_socket.raw.address});
        io.closeSocket(&client.connected_socket.raw);

        if (client.gameplay_state_file.unwrap()) |state_file| {
            state_file.closeBlocking(io);
            client.gameplay_state_file = .none;
        }

        client.submitAccept(io, listening);
    }

    fn submitWrite(client: *Client, io: *Io) void {
        client.operation = .init(.{ .tcp_write = .{
            .connected_socket_handle = client.connected_socket.raw.handle,
            .buffer = client.write_buffer[client.write_buffer_seek..client.write_buffer_end],
        } });
        io.submit(&client.operation);
    }

    /// Returns `true` if another write operation was submitted.
    fn tcpWriteMore(client: *Client, io: *Io) bool {
        assert(client.write_buffer_seek <= client.write_buffer_end);

        if (client.write_buffer_seek < client.write_buffer_end) {
            client.submitWrite(io);
            return true;
        } else {
            // The buffer is fully drained.
            client.write_buffer_seek = 0;
            client.write_buffer_end = 0;
            return false;
        }
    }

    fn submitRead(client: *Client, io: *Io) void {
        client.operation = .init(.{ .tcp_read = .{
            .connected_socket_handle = client.connected_socket.raw.handle,
            .buffer = client.read_buffer[client.read_buffer_end..],
        } });
        io.submit(&client.operation);
    }

    fn rebaseReadBuffer(client: *Client) void {
        if (client.read_buffer_end == client.read_buffer_seek) {
            client.read_buffer_end = 0;
            client.read_buffer_seek = 0;
        } else if (client.read_buffer_seek != 0) {
            const new_end = client.read_buffer_end - client.read_buffer_seek;
            @memmove(
                client.read_buffer[0..new_end],
                client.read_buffer[client.read_buffer_seek..client.read_buffer_end],
            );

            client.read_buffer_seek = 0;
            client.read_buffer_end = new_end;
        }
    }

    const AdvanceFileRwStatus = enum {
        rw_submitted,
        fsync_submitted,
        read_completed,
    };

    fn advanceFileRw(client: *Client, io: *Io, advance_n: usize) AdvanceFileRwStatus {
        const rw = &client.file_rw;
        rw.offset += advance_n;

        var buffers = rw.buffers;
        defer rw.buffers = buffers;

        var remaining = advance_n;

        while (remaining >= buffers[0].slice().len) {
            remaining -= buffers[0].slice().len;
            buffers = buffers[1..];

            if (buffers.len == 0) switch (rw.kind) {
                .read => return .read_completed,
                .write => {
                    client.operation = .init(.{ .file_synchronize = .{
                        .file_handle = rw.handle,
                    } });
                    io.submit(&client.operation);

                    return .fsync_submitted;
                },
            };
        }

        buffers[0].advance(remaining);

        client.operation = switch (rw.kind) {
            .read => .init(.{ .file_read = .{
                .file_handle = rw.handle,
                .buffers = buffers,
                .offset = rw.offset,
            } }),
            .write => .init(.{ .file_write = .{
                .file_handle = rw.handle,
                .buffers = @ptrCast(buffers),
                .offset = rw.offset,
            } }),
        };

        io.submit(&client.operation);
        return .rw_submitted;
    }
};

fn tick(
    io: *Io,
    globals: *const Globals,
    client: *Client,
    io_result_maybe: *Maybe(Io.Operation.Result),
) !Client.State {
    const current_time: Io.Timespec = .collect(io);

    state: switch (client.state) {
        .start => {
            _ = io_result_maybe.take();

            client.send_seq = 0;
            client.write_buffer_seek = 0;
            client.read_buffer_seek = 0;
            client.write_buffer_end = 0;
            client.read_buffer_end = 0;
            client.gameplay = .init;
            client.gameplay_state_file = .none;

            const set_mode: roze.net.SetModeAck = .{
                .ret = .success,
                .mode = .unencrypted,
            };

            comptime assert(Client.write_buffer_size >= roze.net.SetModeAck.full_size);
            const buffer = client.write_buffer[0..roze.net.SetModeAck.full_size];
            client.write_buffer_end = buffer.len;

            set_mode.encode(&.{
                .opcode = .SET_MODE_ACK,
                .encrypted_len = roze.net.SetModeAck.size_headerless,
                .decrypted_len = roze.net.SetModeAck.size_headerless,
                .seq = 0,
            }, buffer);

            continue :state .sending_set_mode;
        },
        .sending_set_mode => {
            if (io_result_maybe.take()) |io_result| {
                assert(io_result == .tcp_write);
                const written = try io_result.tcp_write;
                client.write_buffer_seek += written;
            }

            if (client.tcpWriteMore(io)) return .sending_set_mode;

            client.send_seq = 1;
            continue :state .waiting_login;
        },
        .waiting_login => {
            if (io_result_maybe.take()) |io_result| {
                assert(io_result == .tcp_read);

                const read_n = try io_result.tcp_read;
                if (read_n == 0) return error.EndOfStream;

                client.read_buffer_end += read_n;
                assert(client.read_buffer_end <= client.read_buffer.len);
            }

            if (client.read_buffer_end < roze.net.Header.size) {
                client.submitRead(io);
                return .waiting_login;
            }

            const header: roze.net.Header = .decode(
                client.read_buffer[client.read_buffer_seek..][0..roze.net.Header.size],
            );

            if (header.opcode != .PROTO) return error.UnexpectedOpcode;

            if (client.read_buffer_end < roze.net.Header.size + header.encrypted_len) {
                client.submitRead(io);
                return .waiting_login;
            }

            const body = client.read_buffer[client.read_buffer_seek +
                roze.net.Header.size ..][0..header.encrypted_len];

            var sink: roze.net.Sink = .{
                .buffer = &client.write_buffer,
                .end = &client.write_buffer_end,
                .send_seq = &client.send_seq,
            };

            const get_or_create = handleAccountLogin(globals, body, &sink, current_time) catch |err| switch (err) {
                error.SinkBufferOverflow => |e| return e,
                error.StoreLocked => {
                    client.state = .waiting_login; // retain current state
                    return error.StoreLocked;
                },
                else => |e| {
                    log.warn(
                        "login for connection from {f} failed: {t}",
                        .{ client.connected_socket.raw.address, e },
                    );
                    return e;
                },
            };

            client.read_buffer_seek = 0;
            client.read_buffer_end = 0;

            client.role_id = @backingInt(get_or_create.role_id);
            if (get_or_create.needs_save) {
                globals.sdk_bind.lock = true;

                client.sdk_bind_save_vec_buffer = globals.sdk_bind.getSaveVector(
                    &client.sdk_bind_save_header_buffer,
                );

                client.file_rw = .{
                    .kind = .write,
                    .handle = globals.sdk_bind.file.handle,
                    .buffers = @ptrCast(&client.sdk_bind_save_vec_buffer),
                    .offset = 0,
                };

                continue :state .writing_sdk_bind;
            } else {
                continue :state .start_loading_gameplay_state;
            }
        },
        .writing_sdk_bind => {
            assert(globals.sdk_bind.lock);

            const written_this_tick = if (io_result_maybe.take()) |io_result| result: {
                assert(io_result == .file_write);
                break :result try io_result.file_write;
            } else 0;

            switch (client.advanceFileRw(io, written_this_tick)) {
                .read_completed => unreachable, // writing
                .rw_submitted => return .writing_sdk_bind,
                .fsync_submitted => continue :state .syncing_sdk_bind,
            }
        },
        .syncing_sdk_bind => {
            assert(globals.sdk_bind.lock);

            if (io_result_maybe.take()) |io_result| {
                assert(io_result == .file_synchronize);
                try io_result.file_synchronize;

                globals.sdk_bind.lock = false;
                continue :state .start_loading_gameplay_state;
            }

            return .syncing_sdk_bind;
        },
        .start_loading_gameplay_state => {
            client.gameplay = .init;

            client.gameplay_state_path = mem.printSentinel(
                &client.gameplay_state_path_buffer,
                "{s}/role_{d}.bin",
                .{ globals.gameplay_dir, client.role_id },
                0,
            ) catch {
                log.err("gameplay state path is too long", .{});
                return error.StatePathTooLong;
            };

            client.operation = .init(.{ .file_open = .{
                .path = client.gameplay_state_path,
                .mode = .load,
            } });
            io.submit(&client.operation);

            continue :state .opening_gameplay_state_file;
        },
        .opening_gameplay_state_file => {
            if (io_result_maybe.take()) |io_result| {
                assert(io_result == .file_open);

                const file = io_result.file_open catch |err| switch (err) {
                    error.FileNotFound => {
                        client.operation = .init(.{ .file_open = .{
                            .path = client.gameplay_state_path,
                            .mode = .create,
                        } });
                        io.submit(&client.operation);
                        continue :state .creating_gameplay_state_file;
                    },
                    else => |e| return e,
                };

                client.gameplay_state_file = .wrap(file);

                client.gameplay.writableVector(
                    &client.gameplay_header,
                    &client.gameplay_vec,
                );

                client.file_rw = .{
                    .kind = .read,
                    .handle = client.gameplay_state_file.unwrap().?.handle,
                    .buffers = &client.gameplay_vec,
                    .offset = 0,
                };

                continue :state .reading_gameplay_state_file;
            }

            return .opening_gameplay_state_file;
        },
        .creating_gameplay_state_file => {
            if (io_result_maybe.take()) |io_result| {
                assert(io_result == .file_open);
                client.gameplay_state_file = .wrap(try io_result.file_open);

                // We must write the initial data,
                // so that the subsequent login will encounter the file and read it.

                continue :state .start_saving_gameplay_state;
            }

            return .creating_gameplay_state_file;
        },
        .reading_gameplay_state_file => {
            const read_n = if (io_result_maybe.take()) |io_result| result: {
                assert(io_result == .file_read);
                const read_n = try io_result.file_read;
                if (read_n == 0) return error.SaveFileMalformed;
                break :result read_n;
            } else 0;

            switch (client.advanceFileRw(io, read_n)) {
                .read_completed => continue :state .sending_messages,
                .rw_submitted => return .reading_gameplay_state_file,
                .fsync_submitted => unreachable, // reading
            }
        },
        .start_saving_gameplay_state => {
            client.gameplay.readableVector(
                &client.gameplay_header,
                @ptrCast(&client.gameplay_vec),
            );

            client.file_rw = .{
                .kind = .write,
                .handle = client.gameplay_state_file.unwrap().?.handle,
                .buffers = &client.gameplay_vec,
                .offset = 0,
            };

            continue :state .writing_gameplay_state_file;
        },
        .writing_gameplay_state_file => {
            const write_n = if (io_result_maybe.take()) |io_result| result: {
                assert(io_result == .file_write);
                break :result try io_result.file_write;
            } else 0;

            switch (client.advanceFileRw(io, write_n)) {
                .read_completed => unreachable, // writing
                .rw_submitted => return .writing_gameplay_state_file,
                .fsync_submitted => continue :state .syncing_gameplay_state_file,
            }
        },
        .syncing_gameplay_state_file => {
            if (io_result_maybe.take()) |io_result| {
                assert(io_result == .file_synchronize);
                try io_result.file_synchronize;

                globals.sdk_bind.lock = false;
                continue :state .sending_messages;
            }

            return .syncing_gameplay_state_file;
        },
        .sending_messages => {
            if (io_result_maybe.take()) |io_result| {
                assert(io_result == .tcp_write);
                const written = try io_result.tcp_write;
                client.write_buffer_seek += written;
            }

            if (client.tcpWriteMore(io)) return .sending_messages;

            continue :state .reading_messages;
        },
        .reading_messages => {
            if (io_result_maybe.take()) |io_result| {
                assert(io_result == .tcp_read);

                const read_n = try io_result.tcp_read;
                if (read_n == 0) return error.EndOfStream;

                client.read_buffer_end += read_n;
            }

            assert(client.read_buffer_end <= client.read_buffer.len);
            assert(client.read_buffer_seek <= client.read_buffer_end);

            if (client.read_buffer_end < roze.net.Header.size) {
                client.submitRead(io);
                return .reading_messages;
            }

            var buffered = client.read_buffer[client.read_buffer_seek..client.read_buffer_end];
            var batched: u32 = 0;
            defer if (batched > 1) log.debug(
                "processed batch of {d} messages from {f}",
                .{ batched, client.connected_socket.raw.address },
            );

            var save_requested: bool = false;

            while (buffered.len >= roze.net.Header.size) : ({
                buffered = client.read_buffer[client.read_buffer_seek..client.read_buffer_end];
            }) {
                const header: roze.net.Header = .decode(
                    client.read_buffer[client.read_buffer_seek..][0..roze.net.Header.size],
                );

                if (buffered.len < header.encrypted_len + roze.net.Header.size)
                    break;

                batched += 1;

                const body = buffered[roze.net.Header.size..][0..header.encrypted_len];
                client.read_buffer_seek += header.encrypted_len + roze.net.Header.size;

                switch (header.opcode) {
                    .HB => {
                        if (client.write_buffer.len - client.write_buffer_end < roze.net.Heartbeat.full_size)
                            return error.WriteBufferOverflow;

                        const heartbeat_buffer = client.write_buffer[client.write_buffer_end..][0..roze.net.Heartbeat.full_size];
                        client.write_buffer_end += heartbeat_buffer.len;

                        const heartbeat: roze.net.Heartbeat = .{
                            .timestamp_ms = current_time.toMilliseconds(),
                            .rtt = 0,
                        };

                        const heartbeat_header: roze.net.Header = .{
                            .opcode = .HB,
                            .encrypted_len = roze.net.Heartbeat.size_headerless,
                            .decrypted_len = roze.net.Heartbeat.size_headerless,
                            .seq = client.send_seq,
                        };

                        client.send_seq +%= 1;

                        heartbeat.encode(&heartbeat_header, heartbeat_buffer);
                    },
                    .PROTO => {
                        const message = roze.protobuf.decode(roze.protobuf.gen.CSMsgPkg.Decoded, body) catch
                            return error.BadRequest;

                        const head = message.head orelse return error.BadRequest;

                        var scope: roze.Scope = .{
                            .time = current_time,
                            .sink = .{
                                .buffer = &client.write_buffer,
                                .end = &client.write_buffer_end,
                                .send_seq = &client.send_seq,
                            },
                            .command = .{
                                .id = head.cmd,
                                .data = message.body,
                            },
                            .gameplay = &client.gameplay,
                            .asset_index = globals.asset_index,
                            .store = .{
                                .role_id = client.role_id,
                                .gameplay_state_save_requested = false,
                            },
                            .pak_keys = globals.pak_keys,
                        };

                        roze.commands.execute(&scope) catch |err| switch (err) {
                            error.SinkBufferOverflow => |e| {
                                log.err(
                                    \\sink buffer overflow while executing command with id {d}
                                    \\consider re-evaluating `write_buffer_size`
                                , .{scope.command.id});
                                return e;
                            },
                            else => |e| return e,
                        };

                        if (scope.store.gameplay_state_save_requested) save_requested = true;
                    },
                    _ => |illegal| {
                        log.debug(
                            "received illegal opcode {d} from {f}",
                            .{ @backingInt(illegal), client.connected_socket.raw.address },
                        );
                        return error.UnexpectedOpcode;
                    },
                    else => |unexpected| {
                        log.debug(
                            "unexpected opcode {t} from {f}",
                            .{ unexpected, client.connected_socket.raw.address },
                        );
                        return error.UnexpectedOpcode;
                    },
                }
            }

            client.rebaseReadBuffer();

            if (save_requested) {
                continue :state .start_saving_gameplay_state;
            } else {
                continue :state .sending_messages;
            }
        },
    }
}

const HandleAccountLoginError = roze.net.Sink.Error || error{
    TooManyAccounts,
    StoreLocked,
    BadRequest,
};

const channel_name_length_max = 64;

fn handleAccountLogin(
    globals: *const Globals,
    data: []const u8,
    sink: *roze.net.Sink,
    current_time: Io.Timespec,
) HandleAccountLoginError!roze.he_sdk.Bind.GetOrCreate {
    const message = roze.protobuf.decode(roze.protobuf.gen.CSMsgPkg.Decoded, data) catch
        return error.BadRequest;

    const head = message.head orelse return error.BadRequest;

    if (head.cmd != @backingInt(roze.protobuf.gen.EClientServerCmds.CS_ACCOUNT_LOGIN))
        return error.BadRequest;

    const request = roze.protobuf.decode(roze.protobuf.gen.CS_Account_Login.Decoded, message.body) catch
        return error.BadRequest;

    const channel_name = if (request.channel_name.len == 0)
        "roze"
    else if (request.channel_name.len <= channel_name_length_max)
        request.channel_name
    else
        request.channel_name[0..channel_name_length_max];

    const channel_uid: u64 = blk: {
        if (request.channel_uid.len > 0) {
            if (std.fmt.parseInt(u64, request.channel_uid, 10)) |uid| {
                break :blk uid;
            } else |_| {
                break :blk std.hash.Wyhash.hash(0, request.channel_uid);
            }
        }
        if (request.userid.len > 0) {
            if (std.fmt.parseInt(u64, request.userid, 10)) |uid| {
                break :blk uid;
            } else |_| {
                break :blk std.hash.Wyhash.hash(0, request.userid);
            }
        }
        if (request.hei_token.len > 0) {
            break :blk std.hash.Wyhash.hash(0, request.hei_token);
        }
        break :blk 10001;
    };

    const get_or_create = try globals.sdk_bind.getOrCreate(channel_uid);

    var userid_buf: [channel_name_length_max + 21]u8 = undefined;
    const userid = mem.print(&userid_buf, "{s}_{d}", .{ channel_name, channel_uid }) catch
        unreachable;

    log.info(
        "account login ok: userid={s} role_id={d} world_id={d} ver={s}",
        .{ userid, @backingInt(get_or_create.role_id), globals.world_id, request.version },
    );

    const response: roze.protobuf.gen.SC_Account_Login = .{
        .result = 0,
        .connect_identify_id = @backingInt(get_or_create.role_id),
        .world_id = globals.world_id,
        .timestamp = @intCast(current_time.toSeconds()),
        .brief_role = .{ .role_id = @backingInt(get_or_create.role_id) },
        .userid = userid,
    };

    try sink.send(.SC_ACCOUNT_LOGIN, response);
    return get_or_create;
}

fn readEntireFile(io: *Io, arena: Allocator, path: [:0]const u8) !?[]u8 {
    const file = Io.File.openBlocking(io, path) catch |err| switch (err) {
        error.FileNotFound => return null,
        else => |e| return e,
    };
    defer file.closeBlocking(io);

    var cap: usize = 64 * 1024;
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

fn loadPakKeysOptional(
    io: *Io,
    arena: Allocator,
    store_dir: [:0]const u8,
    explicit_path: ?[:0]const u8,
) ![]const roze.protobuf.gen.PakKey {
    var content_maybe: ?[]u8 = null;
    if (explicit_path) |p| {
        content_maybe = try readEntireFile(io, arena, p);
        if (content_maybe == null) {
            log.warn("--pak-keys file not found at {s}; proceeding with 0 pak keys", .{p});
            return &.{};
        }
    } else {
        content_maybe = try readEntireFile(io, arena, default_pak_keys_file);
        if (content_maybe == null) {
            const store_pak_path = try arena.printSentinel("{s}/{s}", .{ store_dir, default_pak_keys_file }, 0);
            content_maybe = try readEntireFile(io, arena, store_pak_path);
        }
    }

    const raw = content_maybe orelse return &.{};
    return try parsePakKeysJson(arena, raw);
}

fn parsePakKeysJson(arena: Allocator, raw: []const u8) ![]const roze.protobuf.gen.PakKey {
    // Supports either:
    // 1) [{"id": 123, "key": "...", "guid": "..."}, ...]
    // 2) {"pak_keys": [{"id": 123, "key": "..."}, ...]}
    var list: std.ArrayListUnmanaged(roze.protobuf.gen.PakKey) = .empty;
    var i: usize = 0;

    // If wrapped in top-level object {"pak_keys": [...]}, advance to '['
    while (i < raw.len and (raw[i] == ' ' or raw[i] == '\t' or raw[i] == '\r' or raw[i] == '\n')) : (i += 1) {}
    if (i < raw.len and raw[i] == '{') {
        if (mem.indexOfScalarPos(u8, raw, i, '[')) |bracket_pos| {
            i = bracket_pos;
        }
    }

    const Entry = struct {
        id: i32,
        key: []const u8,
        guid: []const u8 = "",
    };

    while (i < raw.len) {
        const obj_start = mem.indexOfScalarPos(u8, raw, i, '{') orelse break;
        var depth: usize = 0;
        var in_str = false;
        var j = obj_start;
        while (j < raw.len) : (j += 1) {
            const c = raw[j];
            if (in_str) {
                if (c == '\\') {
                    j += 1;
                } else if (c == '"') {
                    in_str = false;
                }
            } else {
                if (c == '"') {
                    in_str = true;
                } else if (c == '{') {
                    depth += 1;
                } else if (c == '}') {
                    depth -= 1;
                    if (depth == 0) {
                        j += 1;
                        break;
                    }
                }
            }
        }
        if (depth != 0) break;

        const obj_slice = try arena.dupeSentinel(u8, raw[obj_start..j], 0);
        if (roze.json.parse(Entry, obj_slice)) |entry| {
            if (entry.key.len > 0) {
                try list.append(arena, .{
                    .id = entry.id,
                    .key = entry.key,
                    .guid = entry.guid,
                });
            }
        } else |_| {}

        i = j;
    }

    return list.items;
}

test "parsePakKeysJson parses array and object formats" {
    var arena_instance: std.heap.ArenaAllocator = .init(std.testing.allocator);
    defer arena_instance.deinit();
    const arena = arena_instance.allocator();

    const json1 =
        \\[{"id": 12, "key": "AAAABBBB"}, {"id": 34, "key": "CCCCDDDD", "guid": "0011", "extra": true}]
    ;
    const keys1 = try parsePakKeysJson(arena, json1);
    try std.testing.expectEqual(@as(usize, 2), keys1.len);
    try std.testing.expectEqual(@as(i32, 12), keys1[0].id);
    try std.testing.expectEqualSlices(u8, "AAAABBBB", keys1[0].key);
    try std.testing.expectEqual(@as(i32, 34), keys1[1].id);
    try std.testing.expectEqualSlices(u8, "0011", keys1[1].guid);

    const json2 =
        \\{"pak_keys": [{"id": 99, "key": "KEY99"}]}
    ;
    const keys2 = try parsePakKeysJson(arena, json2);
    try std.testing.expectEqual(@as(usize, 1), keys2.len);
    try std.testing.expectEqual(@as(i32, 99), keys2[0].id);
    try std.testing.expectEqualSlices(u8, "KEY99", keys2[0].key);
}
