const std = @import("std");
const assets = @import("assets.zig");
const Gameplay = @import("Gameplay.zig");

const log = std.log.scoped(.@"roze::ext_save");
const win = std.os.windows;

extern "kernel32" fn CreateFileA(
    path: [*:0]const u8,
    access: u32,
    share: u32,
    sa: ?*anyopaque,
    disposition: u32,
    flags: u32,
    tmpl: ?*anyopaque,
) callconv(.c) win.HANDLE;
extern "kernel32" fn ReadFile(h: win.HANDLE, buf: [*]u8, len: u32, read: *u32, overlapped: ?*anyopaque) callconv(.c) win.BOOL;
extern "kernel32" fn WriteFile(h: win.HANDLE, buf: [*]const u8, len: u32, written: *u32, overlapped: ?*anyopaque) callconv(.c) win.BOOL;
extern "kernel32" fn CloseHandle(h: win.HANDLE) callconv(.c) win.BOOL;
extern "kernel32" fn MoveFileExA(old_path: [*:0]const u8, new_path: [*:0]const u8, flags: u32) callconv(.c) win.BOOL;

const GENERIC_READ: u32 = 0x80000000;
const GENERIC_WRITE: u32 = 0x40000000;
const FILE_SHARE_READ: u32 = 1;
const OPEN_EXISTING: u32 = 3;
const CREATE_ALWAYS: u32 = 2;
const FILE_ATTRIBUTE_NORMAL: u32 = 0x80;
const MOVEFILE_REPLACE_EXISTING: u32 = 1;

pub const main_equip_count = assets.full_unlock.main_equips.len;
pub const sub_equip_count = assets.full_unlock.sub_equips.len;
pub const total_equip_count = main_equip_count + sub_equip_count;
pub const motive_count = assets.full_unlock.all_motives.len;
pub const char_count = Gameplay.Character.count;

const MAGIC: u32 = 0x524F5A45; // "ROZE"
const VERSION: u32 = 1;

pub const ExtState = extern struct {
    magic: u32,
    version: u32,
    horse_skin: i32,
    _pad: u32,
    char_skin_ids: [char_count]u32,
    motive_lock_states: [motive_count]u32,
    motive_skin_ids: [motive_count]u32,
    equip_owner_uids: [total_equip_count]u64,
    equip_lock_states: [total_equip_count]u8,
};

pub var state: ExtState = undefined;
var initialized: bool = false;
var save_path_buf: [512]u8 = @splat(0);
var tmp_path_buf: [520]u8 = @splat(0);
var has_path: bool = false;

fn initDefaults() void {
    state = .{
        .magic = MAGIC,
        .version = VERSION,
        .horse_skin = 201001001,
        ._pad = 0,
        .char_skin_ids = @splat(0),
        .motive_lock_states = @splat(0),
        .motive_skin_ids = @splat(0),
        .equip_owner_uids = @splat(0),
        .equip_lock_states = @splat(0),
    };
    for (assets.full_unlock.main_equips, 0..) |def, i| {
        state.equip_owner_uids[i] = def.owner_inst_id;
    }
    for (assets.full_unlock.sub_equips, 0..) |def, i| {
        state.equip_owner_uids[main_equip_count + i] = def.owner_inst_id;
    }
}

pub fn ensureInitialized() void {
    if (initialized) return;
    initDefaults();
    initialized = true;
}

pub fn init(gameplay_dir: []const u8) void {
    initDefaults();
    initialized = true;

    const suffix = "/role_1337_ext.bin";
    const tmp_suffix = "/role_1337_ext.bin.tmp";
    if (gameplay_dir.len + tmp_suffix.len + 1 > tmp_path_buf.len) return;
    @memcpy(save_path_buf[0..gameplay_dir.len], gameplay_dir);
    @memcpy(save_path_buf[gameplay_dir.len .. gameplay_dir.len + suffix.len], suffix);
    save_path_buf[gameplay_dir.len + suffix.len] = 0;
    const path_slice: [:0]const u8 = save_path_buf[0 .. gameplay_dir.len + suffix.len :0];

    @memcpy(tmp_path_buf[0..gameplay_dir.len], gameplay_dir);
    @memcpy(tmp_path_buf[gameplay_dir.len .. gameplay_dir.len + tmp_suffix.len], tmp_suffix);
    tmp_path_buf[gameplay_dir.len + tmp_suffix.len] = 0;
    has_path = true;

    const h = CreateFileA(path_slice.ptr, GENERIC_READ, FILE_SHARE_READ, null, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, null);
    if (h != win.INVALID_HANDLE_VALUE) {
        defer _ = CloseHandle(h);
        var loaded: ExtState = undefined;
        const dst = std.mem.asBytes(&loaded);
        var total_read: usize = 0;
        while (total_read < dst.len) {
            var n: u32 = 0;
            if (ReadFile(h, dst.ptr + total_read, @intCast(dst.len - total_read), &n, null) == win.BOOL.FALSE) break;
            if (n == 0) break;
            total_read += n;
        }
        if (total_read == dst.len and loaded.magic == MAGIC and loaded.version == VERSION) {
            state = loaded;
            log.info("loaded extended save: {s} ({d} bytes)", .{ path_slice, total_read });
            return;
        }
        log.warn("extended save size/version mismatch ({d}/{d}), reinitializing defaults", .{ total_read, dst.len });
    }
    save();
}

pub fn save() void {
    ensureInitialized();
    if (!has_path) return;

    const tmp_z: [*:0]const u8 = @ptrCast(&tmp_path_buf);
    const dst_z: [*:0]const u8 = @ptrCast(&save_path_buf);

    const h = CreateFileA(tmp_z, GENERIC_WRITE, 0, null, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, null);
    if (h == win.INVALID_HANDLE_VALUE) {
        log.warn("failed to open extended save tmp file for write", .{});
        return;
    }
    const bytes = std.mem.asBytes(&state);
    var off: usize = 0;
    var ok = true;
    while (off < bytes.len) {
        var written: u32 = 0;
        if (WriteFile(h, bytes.ptr + off, @intCast(bytes.len - off), &written, null) == win.BOOL.FALSE or written == 0) {
            ok = false;
            break;
        }
        off += written;
    }
    _ = CloseHandle(h);
    if (ok) {
        _ = MoveFileExA(tmp_z, dst_z, MOVEFILE_REPLACE_EXISTING);
    }
}
