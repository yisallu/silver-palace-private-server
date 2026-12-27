const roze = @import("../roze.zig");
const assets = roze.assets;
const ext_save = roze.ext_save;
const protobuf = roze.protobuf;
const Scope = roze.Scope;

const main_defs = assets.full_unlock.main_equips;
const sub_defs = assets.full_unlock.sub_equips;
const total_equips: usize = main_defs.len + sub_defs.len;
const page_size: usize = 80;

fn ensureInit() void {
    ext_save.ensureInitialized();
}

fn findIndexByUid(uid: u64) ?usize {
    for (main_defs, 0..) |def, i| {
        if (def.uid == uid) return i;
    }
    for (sub_defs, 0..) |def, i| {
        if (def.uid == uid) return main_defs.len + i;
    }
    return null;
}

fn slotOfIndex(idx: usize) u8 {
    if (idx < main_defs.len) return 0; // main equipment slot
    const sidx = idx - main_defs.len;
    if (sidx < 120) return @intCast((sidx % 4) + 1);
    return @intCast(((sidx - 120) / 80) + 1);
}

fn uidOfIndex(idx: usize) u64 {
    if (idx < main_defs.len) return main_defs[idx].uid;
    return sub_defs[idx - main_defs.len].uid;
}

const refine_max_3: []const u32 = &.{ 5, 5, 5 };
const refine_max_2: []const u32 = &.{ 5, 5 };
const refine_max_1: []const u32 = &.{5};

pub fn CS_EQUIPMENT_DATA(scope: *Scope) Scope.Error!void {
    ensureInit();
    const req = try scope.command.take(protobuf.gen.CS_Equipment_Data.Decoded);
    const page_max: u32 = @intCast((total_equips + page_size - 1) / page_size);
    const page_cur: u32 = if (req.page == 0) 1 else if (req.page > page_max) page_max else req.page;

    const start: usize = @as(usize, page_cur - 1) * page_size;
    const end: usize = @min(start + page_size, total_equips);
    const count: usize = end - start;

    var data_buf: [page_size]protobuf.gen.CmdEquipmentData = undefined;
    var enchant_slots_buf: [page_size][4]protobuf.gen.CmdEquipmentEnchantSlot = undefined;

    for (0..count) |k| {
        const idx = start + k;
        if (idx < main_defs.len) {
            const def = main_defs[idx];
            var es_count: usize = 0;
            for (def.enchants) |e| {
                if (e.id != 0) {
                    enchant_slots_buf[k][es_count] = .{ .id = e.id, .level = e.level };
                    es_count += 1;
                }
            }
            const ref_slice: []const u32 = switch (def.refine_cnt) {
                0 => &.{},
                1 => refine_max_1,
                2 => refine_max_2,
                else => refine_max_3,
            };
            data_buf[k] = .{
                .tid = def.tid,
                .uid = def.uid,
                .owner_uid = ext_save.state.equip_owner_uids[idx],
                .is_lock = ext_save.state.equip_lock_states[idx] != 0,
                .refine_level_array = ref_slice,
                .enchant_data = .{
                    .slots = enchant_slots_buf[k][0..es_count],
                    .id_candidate = 0,
                    .total_count = 4,
                },
            };
        } else {
            const def = sub_defs[idx - main_defs.len];
            data_buf[k] = .{
                .tid = def.tid,
                .uid = def.uid,
                .owner_uid = ext_save.state.equip_owner_uids[idx],
                .is_lock = ext_save.state.equip_lock_states[idx] != 0,
                .refine_level_array = &.{},
                .enchant_data = null,
            };
        }
    }

    try scope.sink.send(.SC_EQUIPMENT_DATA, @as(
        protobuf.gen.SC_Equipment_Data,
        .{
            .result = 0,
            .page_cur = page_cur,
            .page_max = page_max,
            .data = data_buf[0..count],
        },
    ));
}

pub fn CS_EQUIPMENT_WEAR(scope: *Scope) Scope.Error!void {
    ensureInit();
    const req = try scope.command.take(protobuf.gen.CS_Equipment_Wear.Decoded);
    var other_uid: u64 = 0;
    var other_owner_uid: u64 = 0;

    if (findIndexByUid(req.uid)) |idx| {
        const target_slot = slotOfIndex(idx);
        const prev_owner = ext_save.state.equip_owner_uids[idx];
        other_owner_uid = prev_owner;

        // Check if target character already wears an equipment in the same slot
        for (0..total_equips) |j| {
            if (j != idx and ext_save.state.equip_owner_uids[j] == req.owner_uid and slotOfIndex(j) == target_slot) {
                other_uid = uidOfIndex(j);
                ext_save.state.equip_owner_uids[j] = prev_owner;
                break;
            }
        }
        ext_save.state.equip_owner_uids[idx] = req.owner_uid;
        ext_save.save();
    }

    try scope.sink.send(.SC_EQUIPMENT_WEAR, @as(
        protobuf.gen.SC_Equipment_Wear,
        .{
            .result = 0,
            .uid = req.uid,
            .owner_uid = req.owner_uid,
            .other_uid = other_uid,
            .other_owner_uid = other_owner_uid,
        },
    ));
}

pub fn CS_EQUIPMENT_UNWEAR(scope: *Scope) Scope.Error!void {
    ensureInit();
    const req = try scope.command.take(protobuf.gen.CS_Equipment_UnWear.Decoded);
    if (findIndexByUid(req.uid)) |idx| {
        if (ext_save.state.equip_owner_uids[idx] == req.owner_uid) {
            ext_save.state.equip_owner_uids[idx] = 0;
            ext_save.save();
        }
    }
    try scope.sink.send(.SC_EQUIPMENT_UNWEAR, @as(
        protobuf.gen.SC_Equipment_UnWear,
        .{
            .result = 0,
            .uid = req.uid,
            .owner_uid = req.owner_uid,
        },
    ));
}

pub fn CS_EQUIPMENT_LOCK(scope: *Scope) Scope.Error!void {
    ensureInit();
    const req = try scope.command.take(protobuf.gen.CS_Equipment_Lock.Decoded);
    if (findIndexByUid(req.uid)) |idx| {
        ext_save.state.equip_lock_states[idx] = if (req.lock_state) 1 else 0;
        ext_save.save();
    }
    try scope.sink.send(.SC_EQUIPMENT_LOCK, @as(
        protobuf.gen.SC_Equipment_Lock,
        .{
            .result = 0,
            .uid = req.uid,
            .lock_state = req.lock_state,
        },
    ));
}
