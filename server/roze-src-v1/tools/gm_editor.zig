const std = @import("std");
const roze = @import("roze");
const Gameplay = roze.Gameplay;
const assets = roze.assets;

const win = std.os.windows;

extern "kernel32" fn CreateFileA(path: [*:0]const u8, access: u32, share: u32, sa: ?*anyopaque, disposition: u32, flags: u32, tmpl: ?*anyopaque) callconv(.c) win.HANDLE;
extern "kernel32" fn ReadFile(h: win.HANDLE, buf: [*]u8, len: u32, read: *u32, overlapped: ?*anyopaque) callconv(.c) win.BOOL;
extern "kernel32" fn WriteFile(h: win.HANDLE, buf: [*]const u8, len: u32, written: *u32, overlapped: ?*anyopaque) callconv(.c) win.BOOL;
extern "kernel32" fn CloseHandle(h: win.HANDLE) callconv(.c) win.BOOL;
extern "kernel32" fn GetLastError() u32;
extern "kernel32" fn Sleep(ms: u32) callconv(.c) void;
extern "kernel32" fn MoveFileExA(old_path: [*:0]const u8, new_path: [*:0]const u8, flags: u32) callconv(.c) win.BOOL;
const MOVEFILE_REPLACE_EXISTING: u32 = 1;

const ERROR_FILE_NOT_FOUND: u32 = 2;
const ERROR_PATH_NOT_FOUND: u32 = 3;
const ERROR_ACCESS_DENIED: u32 = 5;
const ERROR_SHARING_VIOLATION: u32 = 32;

const GENERIC_READ: u32 = 0x80000000;
const GENERIC_WRITE: u32 = 0x40000000;
const FILE_SHARE_READ: u32 = 1;
const OPEN_EXISTING: u32 = 3;
const CREATE_ALWAYS: u32 = 2;
const FILE_ATTRIBUTE_NORMAL: u32 = 0x80;

const GameFile = struct {
    handle: win.HANDLE,

    fn open(path: [*:0]const u8, create: bool) !GameFile {
        var attempt: usize = 0;
        while (true) : (attempt += 1) {
        const h = CreateFileA(path, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ, null, if (create) CREATE_ALWAYS else OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, null);
        if (h != win.INVALID_HANDLE_VALUE) return .{ .handle = h };
        if (attempt == 3) std.debug.print("  打开被占用(杀毒扫描?),最长重试60秒", .{});
        if (attempt >= 3 and attempt % 2 == 0) std.debug.print(".", .{});
        if (attempt >= 120) {
        if (h == win.INVALID_HANDLE_VALUE) {
            return switch (GetLastError()) {
            ERROR_FILE_NOT_FOUND, ERROR_PATH_NOT_FOUND => error.FileNotFound,
            ERROR_ACCESS_DENIED, ERROR_SHARING_VIOLATION => error.AccessDenied,
            else => error.Unexpected,
        };
        }
        Sleep(500);
        }
    }
    }

    fn readAll(f: GameFile, alloc: std.mem.Allocator) ![]u8 {
        var list: std.ArrayListUnmanaged(u8) = .empty;
        var buf: [8192]u8 = undefined;
        while (true) {
            var n: u32 = 0;
            if (ReadFile(f.handle, &buf, buf.len, &n, null) == win.BOOL.FALSE) return error.Unexpected;
            if (n == 0) break;
            try list.appendSlice(alloc, buf[0..n]);
        }
        return list.items;
    }

    fn writeAll(f: GameFile, data: []const u8) !void {
        var off: usize = 0;
        while (off < data.len) {
            var n: u32 = 0;
            if (WriteFile(f.handle, data.ptr + off, @intCast(data.len - off), &n, null) == win.BOOL.FALSE) return error.Unexpected;
            off += n;
        }
    }

    fn close(f: GameFile) void {
        _ = CloseHandle(f.handle);
    }
};

const usage_text =
    \\Roze GM 存档编辑器
    \\用法: roze-gm-editor <存档文件> <操作> [参数]
    \\操作:
    \\  show           查看当前状态
    \\  heal           全队满血
    \\  unlock         解锁全部存档点/传送点
    \\  all            一键:解锁+90级+满血
    \\  level <1-90>   设置所有角色等级(同步突破为0)
    \\注意: 使用前请先关闭 scene-server(stop-servers.bat),编辑后再启动。
;

const BufSpec = struct { len: usize, name: []const u8 };

fn loadData(data: []const u8, gp: *Gameplay, header: *Gameplay.Header) !void {
    const specs: [10]BufSpec = .{
        BufSpec{ .len = @sizeOf(Gameplay.Header), .name = "header" },
        BufSpec{ .len = @sizeOf(Gameplay.Map), .name = "map" },
        BufSpec{ .len = @sizeOf(Gameplay.Character.Set), .name = "char_unlocked" },
        BufSpec{ .len = @sizeOf(@TypeOf(gp.character.bits)), .name = "char_bits" },
        BufSpec{ .len = @sizeOf(@TypeOf(gp.character.motives)), .name = "char_motives" },
        BufSpec{ .len = @sizeOf(@TypeOf(gp.character.snapshots)), .name = "char_snapshots" },
        BufSpec{ .len = @sizeOf(@TypeOf(gp.character_team.members)), .name = "team_members" },
        BufSpec{ .len = @sizeOf(@TypeOf(gp.character_team.bits)), .name = "team_bits" },
        BufSpec{ .len = @sizeOf(@TypeOf(gp.save_point_unlock)), .name = "savepoints" },
        BufSpec{ .len = @sizeOf(@TypeOf(gp.teleport_point_unlock)), .name = "teleports" },
    };
    const fields: [10]*anyopaque = .{
        @ptrCast(header),
        @ptrCast(&gp.map),
        @ptrCast(&gp.character.unlocked),
        @ptrCast(&gp.character.bits),
        @ptrCast(&gp.character.motives),
        @ptrCast(&gp.character.snapshots),
        @ptrCast(&gp.character_team.members),
        @ptrCast(&gp.character_team.bits),
        @ptrCast(&gp.save_point_unlock),
        @ptrCast(&gp.teleport_point_unlock),
    };

    var offset: usize = 0;
    inline for (specs, 0..) |spec, i| {
        if (offset + spec.len > data.len) return error.SaveFileTooShort;
        @memcpy(
            @as([*]u8, @ptrCast(fields[i]))[0..spec.len],
            data[offset..][0..spec.len],
        );
        offset += spec.len;
    }
    if (offset != data.len) return error.SaveFileSizeMismatch;
}

fn saveData(alloc: std.mem.Allocator, path_z: [:0]const u8, gp: *const Gameplay, header: Gameplay.Header) !void {
    const specs: [10]BufSpec = .{
        BufSpec{ .len = @sizeOf(Gameplay.Header), .name = "header" },
        BufSpec{ .len = @sizeOf(Gameplay.Map), .name = "map" },
        BufSpec{ .len = @sizeOf(Gameplay.Character.Set), .name = "char_unlocked" },
        BufSpec{ .len = @sizeOf(@TypeOf(gp.character.bits)), .name = "char_bits" },
        BufSpec{ .len = @sizeOf(@TypeOf(gp.character.motives)), .name = "char_motives" },
        BufSpec{ .len = @sizeOf(@TypeOf(gp.character.snapshots)), .name = "char_snapshots" },
        BufSpec{ .len = @sizeOf(@TypeOf(gp.character_team.members)), .name = "team_members" },
        BufSpec{ .len = @sizeOf(@TypeOf(gp.character_team.bits)), .name = "team_bits" },
        BufSpec{ .len = @sizeOf(@TypeOf(gp.save_point_unlock)), .name = "savepoints" },
        BufSpec{ .len = @sizeOf(@TypeOf(gp.teleport_point_unlock)), .name = "teleports" },
    };
    const fields: [10]*const anyopaque = .{
        @ptrCast(&header),
        @ptrCast(&gp.map),
        @ptrCast(&gp.character.unlocked),
        @ptrCast(&gp.character.bits),
        @ptrCast(&gp.character.motives),
        @ptrCast(&gp.character.snapshots),
        @ptrCast(&gp.character_team.members),
        @ptrCast(&gp.character_team.bits),
        @ptrCast(&gp.save_point_unlock),
        @ptrCast(&gp.teleport_point_unlock),
    };

    var total: usize = 0;
    for (specs) |s| total += s.len;

    const out = try alloc.alloc(u8, total);
    defer alloc.free(out);

    var offset: usize = 0;
    inline for (specs, 0..) |spec, i| {
        @memcpy(out[offset..][0..spec.len], @as([*]const u8, @ptrCast(fields[i]))[0..spec.len]);
        offset += spec.len;
    }

    // 写到临时文件,再原子替换目标(避开杀毒软件对目标文件的锁定)
    const tmp = try std.fmt.allocPrint(alloc, "{s}.new", .{path_z});
    const tmp_z_bytes = try alloc.alloc(u8, tmp.len + 1);
    @memcpy(tmp_z_bytes[0..tmp.len], tmp);
    tmp_z_bytes[tmp.len] = 0;
    const tmp_z: [:0]const u8 = tmp_z_bytes[0..tmp.len :0];
    {
        var file = try GameFile.open(tmp_z, true);
        defer file.close();
        try file.writeAll(out);
    }

    Sleep(1500); // 让杀毒先扫完新写的临时文件

    var attempt: usize = 0;
    while (true) : (attempt += 1) {
        if (MoveFileExA(tmp_z.ptr, path_z.ptr, MOVEFILE_REPLACE_EXISTING) == win.BOOL.TRUE) break;
        const code = GetLastError();
        if (code == ERROR_FILE_NOT_FOUND or code == ERROR_PATH_NOT_FOUND) return error.Unexpected;
        if (attempt == 0) std.debug.print("  目标被占用(杀毒扫描?),最长等待5分钟", .{});
        if (attempt % 4 == 0) std.debug.print(".", .{});
        if (attempt >= 1800) {
            std.debug.print("\n[失败] 文件长时间被锁。请在 腾讯电脑管家/杀毒软件 信任区添加游戏目录后重试。\n", .{});
            return error.Unexpected;
        }
        Sleep(500);
    }
}

fn countSet(set: anytype, comptime total: usize) usize {
    var n: usize = 0;
    for (0..total) |i| if (set.isSet(i)) {
        n += 1;
    };
    return n;
}

pub fn main(init: std.process.Init.Minimal) !void {
    var arena_state = std.heap.ArenaAllocator.init(std.heap.page_allocator);
    defer arena_state.deinit();
    const alloc = arena_state.allocator();

    var argv = try init.args.iterateAllocator(alloc);
    _ = argv.next(); // 跳过程序自身路径

    const path = argv.next() orelse {
        std.debug.print("{s}", .{usage_text});
        return;
    };
    const op = argv.next() orelse {
        std.debug.print("{s}", .{usage_text});
        return;
    };

    const path_z_bytes = try alloc.alloc(u8, path.len + 1);
    @memcpy(path_z_bytes[0..path.len], path);
    path_z_bytes[path.len] = 0;
    const path_z: [:0]const u8 = path_z_bytes[0..path.len :0];

    std.debug.print("\n", .{});

    const save_file = GameFile.open(path_z, false) catch |err| switch (err) {
        error.FileNotFound => {
            std.debug.print("[错误] 找不到存档文件: {s}\n", .{path});
            return;
        },
        else => return err,
    };
    defer save_file.close();

    const data = try save_file.readAll(alloc);

    var gameplay: Gameplay = .init;
    var header: Gameplay.Header = undefined;
    loadData(data, &gameplay, &header) catch |err| switch (err) {
        error.SaveFileSizeMismatch => {
            std.debug.print("[错误] 存档尾部有多余数据({d} 字节),中止以防损坏。\n", .{data.len});
            return;
        },
        else => return err,
    };

    if (header.state_version != 1) {
        std.debug.print("[错误] 存档版本 {d} 与编辑器版本 {d} 不一致,中止。\n", .{ header.state_version, 1 });
        return;
    }

    const character = &gameplay.character;

    var asset_index: assets.Index = undefined;
    var asset_ready = false;
    if (std.mem.eql(u8, op, "heal") or std.mem.eql(u8, op, "all")) {
        try asset_index.init(alloc);
        asset_ready = true;
    }

    if (std.mem.eql(u8, op, "show")) {
        std.debug.print("当前存档状态:\n", .{});
        std.debug.print("  地图 id: {d}  天气: {d}  存档点索引: {d}\n", .{
            gameplay.map.id,
            @backingInt(gameplay.map.bits.weather),
            gameplay.map.save_point_index,
        });
        std.debug.print("  存档点解锁: {d}/{d}\n", .{
            countSet(&gameplay.save_point_unlock, assets.npc_lists.save_point_npc_ids.len),
            assets.npc_lists.save_point_npc_ids.len,
        });
        std.debug.print("  传送点解锁: {d}/{d}\n", .{
            countSet(&gameplay.teleport_point_unlock, assets.npc_lists.teleport_point_npc_ids.len),
            assets.npc_lists.teleport_point_npc_ids.len,
        });
        var it = character.iterator();
        while (it.next()) |index| {
            const bits = character.bits[@backingInt(index)];
            const snapshot_maybe = character.snapshots[@backingInt(index)];
            var hp_text: []const u8 = "未出场";
            var hp_buf: [32]u8 = undefined;
            if (snapshot_maybe.unwrap()) |snapshot| {
                hp_text = try std.fmt.bufPrint(&hp_buf, "{d}", .{snapshot.hp});
            }
            std.debug.print("  角色 #{d:<3} 等级 {d:<3} 突破 {d}  HP {s}\n", .{
                @backingInt(index),
                bits.level.toInt(),
                bits.break_level.toInt(),
                hp_text,
            });
        }
        return;
    }

    var modified = false;

    if (std.mem.eql(u8, op, "heal")) {
        var it = character.iterator();
        while (it.next()) |index| {
            const bits = character.bits[@backingInt(index)];
            if (character.snapshots[@backingInt(index)].unwrap()) |snapshot_prev| {
                const dev_attributes = asset_index.getDevelopAttributes(index);
                const maxhp: i32 = dev_attributes.maxhp *
                    assets.getScaleForLevel(.scale_maxhp, bits.level, bits.break_level);

                character.snapshots[@backingInt(index)] = .wrap(.{
                    .hp = maxhp,
                    .permanent_liquid = snapshot_prev.permanent_liquid,
                });
                std.debug.print("  角色 #{d}: HP -> {d}\n", .{ @backingInt(index), maxhp });
                modified = true;
            }
        }
        if (!modified) std.debug.print("  没有出场中的角色需要恢复。\n", .{});
    } else if (std.mem.eql(u8, op, "unlock")) {
        gameplay.save_point_unlock.setRangeValue(.{ .start = 0, .end = assets.npc_lists.save_point_npc_ids.len }, true);
        gameplay.teleport_point_unlock.setRangeValue(.{ .start = 0, .end = assets.npc_lists.teleport_point_npc_ids.len }, true);
        std.debug.print("  已解锁: 存档点 {d}/{d},传送点 {d}/{d}\n", .{
            assets.npc_lists.save_point_npc_ids.len,  assets.npc_lists.save_point_npc_ids.len,
            assets.npc_lists.teleport_point_npc_ids.len,  assets.npc_lists.teleport_point_npc_ids.len,
        });
        modified = true;
    } else if (std.mem.eql(u8, op, "all")) {
        gameplay.save_point_unlock.setRangeValue(.{ .start = 0, .end = assets.npc_lists.save_point_npc_ids.len }, true);
        gameplay.teleport_point_unlock.setRangeValue(.{ .start = 0, .end = assets.npc_lists.teleport_point_npc_ids.len }, true);
        var it_all = character.iterator();
        while (it_all.next()) |index| {
            const bits = &character.bits[@backingInt(index)];
            bits.level = @enumFromInt(80);
            bits.break_level = @enumFromInt(6);
            bits.exp = .zero;
            if (character.snapshots[@backingInt(index)].unwrap()) |snapshot_prev| {
                const dev_attributes = asset_index.getDevelopAttributes(index);
                const maxhp: i32 = dev_attributes.maxhp *
                    assets.getScaleForLevel(.scale_maxhp, bits.level, bits.break_level);
                character.snapshots[@backingInt(index)] = .wrap(.{
                    .hp = maxhp,
                    .permanent_liquid = snapshot_prev.permanent_liquid,
                });
            }
        }
        std.debug.print("  已完成: 传送/存档点全解锁, 全角色80级满破, 全队满血\n", .{});
        modified = true;
    } else if (std.mem.eql(u8, op, "level")) {
        const level_arg = argv.next() orelse {
            std.debug.print("[错误] level 操作需要等级参数: level <1-80>\n", .{});
            return;
        };
        const want = try std.fmt.parseInt(u7, level_arg, 10);
        if (want < 1 or want > 80) {
            std.debug.print("[错误] 等级必须在 1-80 之间。\n", .{});
            return;
        }
        var it = character.iterator();
        while (it.next()) |index| {
            const bits = &character.bits[@backingInt(index)];
            bits.level = @enumFromInt(want);
            const bl: u3 = if (want >= 70) 6 else if (want >= 60) 5 else if (want >= 50) 4 else if (want >= 40) 3 else if (want >= 30) 2 else if (want >= 20) 1 else 0;
            bits.break_level = @enumFromInt(bl);
            bits.exp = .zero;
            std.debug.print("  角色 #{d}: 等级 -> {d}\n", .{ @backingInt(index), want });
        }
        modified = true;
    } else {
        std.debug.print("[错误] 未知操作: {s}\n{s}", .{ op, usage_text });
        return;
    }

    if (modified) {
        const backup = try std.fmt.allocPrint(alloc, "{s}.bak", .{path});
        const backup_z_bytes = try alloc.alloc(u8, backup.len + 1);
        @memcpy(backup_z_bytes[0..backup.len], backup);
        backup_z_bytes[backup.len] = 0;
        const backup_z: [:0]const u8 = backup_z_bytes[0..backup.len :0];
        var backup_file = try GameFile.open(backup_z, true);
        defer backup_file.close();
        try backup_file.writeAll(data);

        try saveData(alloc, path_z, &gameplay, .{ .state_version = 1 });
        std.debug.print("[完成] 已保存(备份: {s})\n", .{backup});
    }
}
