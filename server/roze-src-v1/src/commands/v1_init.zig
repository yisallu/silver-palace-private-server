const roze = @import("../roze.zig");
const assets = roze.assets;
const ext_save = roze.ext_save;
const protobuf = roze.protobuf;
const Gameplay = roze.Gameplay;
const Scope = roze.Scope;

const motive_defs = assets.full_unlock.all_motives;
const motive_page_size: usize = 50;

fn findMotiveIndex(uid: u64) ?usize {
    for (motive_defs, 0..) |def, i| {
        if (def.uid == uid) return i;
    }
    return null;
}

pub fn CS_MOTIVE_QUERY(scope: *Scope) Scope.Error!void {
    ext_save.ensureInitialized();
    const req = try scope.command.take(protobuf.gen.CS_Motive_Query.Decoded);
    const page_max: u32 = @intCast((motive_defs.len + motive_page_size - 1) / motive_page_size);
    const page_cur: u32 = if (req.page == 0) 1 else if (req.page > page_max) page_max else req.page;

    const start: usize = @as(usize, page_cur - 1) * motive_page_size;
    const end: usize = @min(start + motive_page_size, motive_defs.len);
    const count: usize = end - start;

    var elems_buf: [motive_page_size]protobuf.gen.CmdMotiveData = undefined;
    for (0..count) |k| {
        const idx = start + k;
        const def = motive_defs[idx];
        elems_buf[k] = .{
            .motive_uniq_id = def.uid,
            .claim_time = 1760000000000,
            .level = 80,
            .refine = 5,
            .lock_state = ext_save.state.motive_lock_states[idx],
            .exp = 0,
            .break_level = 7,
            .motive_id = def.motive_id,
            .skin_id = ext_save.state.motive_skin_ids[idx],
        };
    }

    try scope.sink.send(.SC_MOTIVE_QUERY, @as(
        protobuf.gen.SC_Motive_Query,
        .{
            .result = 0,
            .page_cur = page_cur,
            .page_max = page_max,
            .motive_elems = elems_buf[0..count],
            .unlocked_skin_ids = if (page_cur == 1) assets.full_unlock.motive_skin_ids else &.{},
        },
    ));
}

pub fn CS_MOTIVE_EQUIP(scope: *Scope) Scope.Error!void {
    const req = try scope.command.take(protobuf.gen.CS_Motive_Equip.Decoded);
    if (Gameplay.Character.Index.fromInstId(req.inst_id)) |target_idx| {
        // If another character held this motive, swap/clear it
        const prev_motive = scope.gameplay.character.motives[target_idx.toInt()];
        for (&scope.gameplay.character.motives, 0..) |*slot, i| {
            if (i != target_idx.toInt() and @backingInt(slot.*) == req.motive_uniq_id) {
                slot.* = prev_motive;
                break;
            }
        }
        scope.gameplay.character.motives[target_idx.toInt()] = if (req.motive_uniq_id != 0)
            .wrap(@enumFromInt(req.motive_uniq_id))
        else
            .none;
        scope.store.requestGameplayStateSave();
    }
    try scope.sink.send(.SC_MOTIVE_EQUIP, @as(
        protobuf.gen.SC_Motive_Equip,
        .{
            .result = 0,
            .motive_uniq_id = req.motive_uniq_id,
            .inst_id = req.inst_id,
        },
    ));
}

pub fn CS_MOTIVE_UNEQUIP(scope: *Scope) Scope.Error!void {
    const req = try scope.command.take(protobuf.gen.CS_Motive_Unequip.Decoded);
    if (Gameplay.Character.Index.fromInstId(req.inst_id)) |target_idx| {
        scope.gameplay.character.motives[target_idx.toInt()] = .none;
        scope.store.requestGameplayStateSave();
    }
    try scope.sink.send(.SC_MOTIVE_UNEQUIP, @as(
        protobuf.gen.SC_Motive_Unequip,
        .{
            .result = 0,
            .motive_uniq_id = req.motive_uniq_id,
            .inst_id = req.inst_id,
        },
    ));
}

pub fn CS_MOTIVE_LOCK(scope: *Scope) Scope.Error!void {
    ext_save.ensureInitialized();
    const req = try scope.command.take(protobuf.gen.CS_Motive_Lock.Decoded);
    if (findMotiveIndex(req.motive_uniq_id)) |idx| {
        ext_save.state.motive_lock_states[idx] = if (req.lock_state) 1 else 0;
        ext_save.save();
    }
    try scope.sink.send(.SC_MOTIVE_LOCK, @as(
        protobuf.gen.SC_Motive_Lock,
        .{
            .result = 0,
            .motive_uniq_id = req.motive_uniq_id,
            .lock_state = req.lock_state,
        },
    ));
}

pub fn CS_MOTIVE_CHANGE_SKIN_REQ(scope: *Scope) Scope.Error!void {
    ext_save.ensureInitialized();
    const req = try scope.command.take(protobuf.gen.CS_Motive_Change_Skin_Req.Decoded);
    if (findMotiveIndex(req.motive_uniq_id)) |idx| {
        ext_save.state.motive_skin_ids[idx] = req.skin_id;
        ext_save.save();
    }
    try scope.sink.send(.SC_MOTIVE_CHANGE_SKIN_RSP, @as(
        protobuf.gen.SC_Motive_Change_Skin_Rsp,
        .{
            .result = 0,
            .motive_uniq_id = req.motive_uniq_id,
            .skin_id = req.skin_id,
        },
    ));
}

pub fn CS_VEHICLE_DATA_REQ(scope: *Scope) Scope.Error!void {
    ext_save.ensureInitialized();
    const owned_vehicles: []const protobuf.gen.OneVehicleData = &.{
        .{
            .uid = 1,
            .id = assets.full_unlock.vehicle_id,
            .skin_ids = assets.full_unlock.vehicle_skin_ids,
        },
    };
    try scope.sink.send(.SC_VEHICLE_DATA_RSP, @as(
        protobuf.gen.SC_Vehicle_Data_Rsp,
        .{
            .result = 0,
            .equipped = .{
                .uid = 1,
                .id = assets.full_unlock.vehicle_id,
                .skin_id = ext_save.state.horse_skin,
            },
            .vehicle_data = .{
                .owned = owned_vehicles,
                .unowned = &.{},
            },
        },
    ));
}

pub fn CS_VEHICLE_CHANGE_REQ(scope: *Scope) Scope.Error!void {
    ext_save.ensureInitialized();
    const req = try scope.command.take(protobuf.gen.CS_Vehicle_Change_Req.Decoded);
    if (req.skin_id > 0) {
        ext_save.state.horse_skin = req.skin_id;
        ext_save.save();
    }
    try scope.sink.send(.SC_VEHICLE_CHANGE_RSP, @as(
        protobuf.gen.SC_Vehicle_Change_Rsp,
        .{
            .result = 0,
            .uid = if (req.uid != 0) req.uid else 1,
            .skin_id = ext_save.state.horse_skin,
        },
    ));
}

pub fn CS_VEHICLE_HORSE_PARAM_REQ(scope: *Scope) Scope.Error!void {
    try scope.sink.send(.SC_VEHICLE_HORSE_PARAM_RSP, @as(
        protobuf.gen.SC_Vehicle_Horse_Param_Rsp,
        .{
            .result = 0,
            .butler = .{ .riding_cost_reduce_ratio = 5000 },
        },
    ));
}

pub fn CS_WORLD_SKILL_TREE_DATA_REQ(scope: *Scope) Scope.Error!void {
    const t1 = assets.full_unlock.world_skill_tree_1;
    const t2 = assets.full_unlock.world_skill_tree_2;
    var nodes_1: [t1.len]protobuf.gen.WorldSkillTreeNodeInfo = undefined;
    var nodes_2: [t2.len]protobuf.gen.WorldSkillTreeNodeInfo = undefined;

    for (&nodes_1, t1) |*slot, def| {
        slot.* = .{ .node_id = def.node_id, .level = def.level };
    }
    for (&nodes_2, t2) |*slot, def| {
        slot.* = .{ .node_id = def.node_id, .level = def.level };
    }

    const trees: []const protobuf.gen.WorldSkillTreeInfo = &.{
        .{ .tree_type = 1, .skill_points = 999, .nodes = &nodes_1 },
        .{ .tree_type = 2, .skill_points = 999, .nodes = &nodes_2 },
    };

    try scope.sink.send(.SC_WORLD_SKILL_TREE_DATA_RSP, @as(
        protobuf.gen.SC_WorldSkillTree_Data_Rsp,
        .{
            .result = 0,
            .trees = trees,
        },
    ));
}

pub fn CS_NPC_INTERACT_RECORD_GET_DATA(scope: *Scope) Scope.Error!void {
    try scope.sink.send(.SC_NPC_INTERACT_RECORD_GET_DATA, @as(
        protobuf.gen.SC_NpcInteractRecord_Get_Data,
        .init,
    ));
}

pub fn CS_CHARGE_DEBT_STATE_REQ(scope: *Scope) Scope.Error!void {
    try scope.sink.send(.SC_CHARGE_DEBT_STATE_RSP, @as(
        protobuf.gen.SC_Charge_Debt_State_Rsp,
        .{
            .result = 0,
            .state = .ENM_CHARGE_DEBT_STATE_NORMAL,
            .debt_vc_amount = 0,
            .restricted_until = 0,
        },
    ));
}

pub fn CS_LOCK_PICKING_DATA_REQ(scope: *Scope) Scope.Error!void {
    try scope.sink.send(.SC_LOCK_PICKING_DATA_RSP, @as(
        protobuf.gen.SC_LockPicking_Data_Rsp,
        .{
            .result = 0,
            .info = .{
                .level = 10,
                .exp = 0,
                .pin_info = .{
                    .quality = 3,
                    .count = 99,
                    .durability = 100,
                    .pin_recover_time = 0,
                    .max_count = 99,
                    .max_durability = 100,
                },
            },
        },
    ));
}

pub fn CS_BLINDBOX_ACTIVITY_DATA_REQ(scope: *Scope) Scope.Error!void {
    const request = try scope.command.take(protobuf.gen.CS_BlindboxActivity_Data_Req.Decoded);
    try scope.sink.send(.SC_BLINDBOX_ACTIVITY_DATA_RSP, @as(
        protobuf.gen.SC_BlindboxActivity_Data_Rsp,
        .{
            .result = 0,
            .info = .{
                .activity_id = request.activity_id,
                .draw_records = &.{},
            },
        },
    ));
}

pub fn CS_DISABLE_FUNCTION_LIST(scope: *Scope) Scope.Error!void {
    try scope.sink.send(.SC_DISABLE_FUNCTION_LIST, @as(
        protobuf.gen.SC_DisableFunctionList,
        .init,
    ));
}

pub fn CS_PROFILE_FULL_DATA_REQ(scope: *Scope) Scope.Error!void {
    try scope.sink.send(.SC_PROFILE_FULL_DATA_RSP, @as(
        protobuf.gen.SC_Profile_Full_Data_Rsp,
        .{
            .result = 0,
            .profile_data = .{
                .uid = scope.store.role_id,
                .name = "xeondev",
                .level = 80,
                .show_game_progress = true,
                .world_level = 7,
                .character_unlock_count = @intCast(Gameplay.Character.count),
                .motive_unlock_count = 72,
                .platform_data = .init,
                .gender = .ENM_GENDER_FEMALE,
            },
        },
    ));
}

pub fn CS_CHAT_GET_CONV_LIST(scope: *Scope) Scope.Error!void {
    try scope.sink.send(.SC_CHAT_GET_CONV_LIST, @as(
        protobuf.gen.SC_Chat_Get_Conv_List,
        .init,
    ));
}

pub fn CS_NEWSPAPER_ALL_REQ(scope: *Scope) Scope.Error!void {
    try scope.sink.send(.SC_NEWSPAPER_ALL_RSP, @as(
        protobuf.gen.SC_Newspaper_All_Rsp,
        .init,
    ));
}

pub fn CS_ACHIEVEMENT_QUERY(scope: *Scope) Scope.Error!void {
    try scope.sink.send(.SC_ACHIEVEMENT_QUERY, @as(
        protobuf.gen.SC_Achievement_Query,
        .{
            .result = 0,
            .data = .init,
        },
    ));
}

pub fn CS_NPC_POS_REQ(scope: *Scope) Scope.Error!void {
    try scope.sink.send(.SC_NPC_POS_RES, @as(
        protobuf.gen.SC_Npc_Pos_Res,
        .init,
    ));
}

pub fn CS_SIGN_GIFT_LIST_REQ(scope: *Scope) Scope.Error!void {
    try scope.sink.send(.SC_SIGN_GIFT_LIST_RSP, @as(
        protobuf.gen.SC_Sign_Gift_List_Rsp,
        .init,
    ));
}

pub fn CS_WANTED_GEM_CHAIN_REQ(scope: *Scope) Scope.Error!void {
    try scope.sink.send(.SC_WANTED_GEM_CHAIN_RSP, @as(
        protobuf.gen.SC_Wanted_Gem_Chain_Rsp,
        .{
            .result = 0,
            .gem_chain = .init,
        },
    ));
}

pub fn CS_CHARGE_GOODS_LIST(scope: *Scope) Scope.Error!void {
    try scope.sink.send(.SC_CHARGE_GOODS_LIST, @as(
        protobuf.gen.SC_Charge_Goods_List,
        .init,
    ));
}

pub fn CS_TEXT_MASK_QUERY_REQ(scope: *Scope) Scope.Error!void {
    try scope.sink.send(.SC_TEXT_MASK_QUERY_RSP, @as(
        protobuf.gen.SC_Text_Mask_Query_Rsp,
        .init,
    ));
}

pub fn CS_FRIEND_SETTING_LIST_REQ(scope: *Scope) Scope.Error!void {
    try scope.sink.send(.SC_FRIEND_SETTING_LIST_RSP, @as(
        protobuf.gen.SC_Friend_Setting_List_Rsp,
        .init,
    ));
}

pub fn CS_FRIEND_UPDATE_SETTING_REQ(scope: *Scope) Scope.Error!void {
    try scope.sink.send(.SC_FRIEND_UPDATE_SETTING_RSP, @as(
        protobuf.gen.SC_Friend_Update_Setting_Rsp,
        .{
            .result = 0,
            .setting_data = .init,
        },
    ));
}

pub fn CS_FOLLOW_REWARD_REQ(scope: *Scope) Scope.Error!void {
    try scope.sink.send(.SC_FOLLOW_REWARD_RSP, @as(
        protobuf.gen.SC_Follow_Reward_Rsp,
        .init,
    ));
}

pub fn CS_LOCATION_SYNC(_: *Scope) Scope.Error!void {
    // Periodic 0.5s client position sync (UDP); no response required.
}

pub fn CS_PROGRESS_EVENT_TRIGGER(scope: *Scope) Scope.Error!void {
    const req = try scope.command.take(protobuf.gen.CS_Progress_Event_Trigger.Decoded);
    try scope.sink.send(.SC_PROGRESS_EVENT_TRIGGER, @as(
        protobuf.gen.SC_Progress_Event_Trigger,
        .{
            .result = 0,
            .event = req.event,
            .args = &.{},
        },
    ));
}

pub fn CS_REQ_ABYSS_INFO(scope: *Scope) Scope.Error!void {
    try scope.sink.send(.SC_RES_ABYSS_INFO, @as(
        protobuf.gen.SC_Res_Abyss_Info,
        .{
            .result = 0,
            .abyss_data = .init,
            .active_abyss_list = &.{},
        },
    ));
}

pub fn CS_GET_REWARD(scope: *Scope) Scope.Error!void {
    const req = try scope.command.take(protobuf.gen.CS_Get_Reward.Decoded);
    try scope.sink.send(.SC_GET_REWARD, @as(
        protobuf.gen.SC_Get_Reward,
        .{
            .result = 0,
            .method = req.method,
            .items = &.{},
            .extra_items = &.{},
            .multi_act_items = &.{},
        },
    ));
}

pub fn CS_PROFILE_QUERY_REQ(scope: *Scope) Scope.Error!void {
    try scope.sink.send(.SC_PROFILE_QUERY_RSP, @as(
        protobuf.gen.SC_Profile_Query_Rsp,
        .{
            .result = 0,
            .query_result_list = &.{},
        },
    ));
}
