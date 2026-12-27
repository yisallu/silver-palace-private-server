const std = @import("std");

const roze = @import("../roze.zig");
const protobuf = roze.protobuf;
const packers = roze.protobuf.packers;
const Scope = roze.Scope;
const assets = roze.assets;

const log = std.log.scoped(.@"roze::commands::account");

pub fn CS_SCHEMA_INFO_SYNC(scope: *Scope) Scope.Error!void {
    const response: protobuf.gen.SC_Schema_Info_Sync = .{
        .result = 0,
        .login_id = scope.store.role_id,
    };

    try scope.sink.send(.SC_SCHEMA_INFO_SYNC, response);
}

pub fn CS_ROLE_LOGIN(scope: *Scope) Scope.Error!void {
    const response: protobuf.gen.SC_Role_Login = .{
        .result = 0,
        .game_svr_url = "",
        .port = 0,
        .map_id = scope.gameplay.map.id,
        .today_first_login = true,
        .current_savepoint = assets.npc_lists.save_point_npc_ids[scope.gameplay.map.save_point_index],
        .is_inited_name = true,
        .time_zone_offset_seconds = 0,
        .login_id = scope.store.role_id,
    };

    try scope.sink.send(.SC_ROLE_LOGIN, response);
}

pub fn CS_CREATE_ROLE(scope: *Scope) Scope.Error!void {
    const request = try scope.command.take(protobuf.gen.CS_Create_Role.Decoded);
    log.info("received create role request: role_name={s} second_role_name={s}", .{
        request.role_name,
        request.second_role_name,
    });

    const response: protobuf.gen.SC_Create_Role = .{
        .result = 0,
        .brief_role = .{ .role_id = scope.store.role_id },
    };

    try scope.sink.send(.SC_CREATE_ROLE, response);
}

pub fn CS_REQ_ROLE_LOGOUT(scope: *Scope) Scope.Error!void {
    const request = try scope.command.take(protobuf.gen.CS_Role_Logout.Decoded);
    const response: protobuf.gen.SC_Role_Logout = .{
        .result = 0,
        .role_id = if (request.role_id != 0) request.role_id else scope.store.role_id,
        .internal_error_code = 0,
    };

    try scope.sink.send(.SC_ROLE_LOGOUT, response);
}

pub fn CS_PAK_KEY_QUERY(scope: *Scope) Scope.Error!void {
    const request = try scope.command.take(protobuf.gen.CS_Pak_Key_Query.Decoded);
    log.info(
        "received CS_PAK_KEY_QUERY: env={s} plat={s} region={s} ver={s} platform={s} (configured_keys={d})",
        .{ request.env, request.plat, request.region, request.version, request.platform, scope.pak_keys.len },
    );

    if (scope.pak_keys.len == 0) {
        const response: protobuf.gen.SC_Pak_Key_Ntf = .{
            .pak_keys = &.{},
            .is_finished = true,
            .result = 0,
        };
        try scope.sink.send(.SC_PAK_KEY_NTF, response);
        return;
    }

    const batch_size: usize = 200;
    var offset: usize = 0;
    while (offset < scope.pak_keys.len) {
        const end = @min(offset + batch_size, scope.pak_keys.len);
        const is_finished = (end == scope.pak_keys.len);
        const response: protobuf.gen.SC_Pak_Key_Ntf = .{
            .pak_keys = scope.pak_keys[offset..end],
            .is_finished = is_finished,
            .result = 0,
        };
        try scope.sink.send(.SC_PAK_KEY_NTF, response);
        offset = end;
    }
}

fn buildDefaultRoleBaseInfo(role_id: u64) protobuf.gen.RoleBaseInfo {
    var base_info: protobuf.gen.RoleBaseInfo = .{
        .role_id = role_id,
        .role_name = "xeondev",
        .gender = .ENM_GENDER_FEMALE,
        .role_name_inited = true,
        .level_data = .{
            .world_level_max = 7,
            .world_level_cur = 7,
            .team_level = 80,
            .team_exp = 0,
        },
        .second_role_name = "reversedrooms",
    };

    base_info.player_attr = &.{
        .{
            .attr_type = @backingInt(protobuf.gen.PlayerAttrType.ENM_PLAYER_ATTR_COIN),
            .value = .{ .value_uint32 = 99999999 },
        },
        .{
            .attr_type = @backingInt(protobuf.gen.PlayerAttrType.ENM_PLAYER_ATTR_SATIETY),
            .value = .{ .value_uint32 = 100 },
        },
        .{
            .attr_type = @backingInt(protobuf.gen.PlayerAttrType.ENM_PLAYER_ATTR_STAMINA_CUR),
            .value = .{ .value_uint32 = 240 },
        },
        .{
            .attr_type = @backingInt(protobuf.gen.PlayerAttrType.ENM_PLAYER_ATTR_STAMINA_FULLTIME),
            .value = .{ .value_uint32 = 0 },
        },
    };

    return base_info;
}

pub fn CS_ACCOUNT_INFO_QUERY_REQ(scope: *Scope) Scope.Error!void {
    const response: protobuf.gen.SC_Account_Info_Query_Rsp = .{
        .result = 0,
        .base_info = buildDefaultRoleBaseInfo(scope.store.role_id),
    };
    try scope.sink.send(.SC_ACCOUNT_INFO_QUERY_RSP, response);
}

pub fn CS_SET_LANGUAGE_REQ(scope: *Scope) Scope.Error!void {
    const request = try scope.command.take(protobuf.gen.CS_Set_Language_Req.Decoded);
    const response: protobuf.gen.SC_Set_Language_Rsp = .{
        .result = 0,
        .language = request.language,
    };
    try scope.sink.send(.SC_SET_LANGUAGE_RSP, response);
}

pub fn CS_ENTER_MAP(scope: *Scope) Scope.Error!void {
    const request = try scope.command.take(protobuf.gen.CS_Enter_Map.Decoded);
    log.info("received enter map request: {any}", .{request});

    var unlocked_savepoints_buffer: packers.UnlockedSavepointsBuffer = undefined;
    const unlocked_savepoints = packers.packUnlockedSavepoints(
        &unlocked_savepoints_buffer,
        &scope.gameplay.save_point_unlock,
    );

    var unlocked_teleport_id_list_buffer: packers.UnlockedTeleportsBuffer = undefined;
    const unlocked_teleport_id_list = packers.packUnlockedTeleportIdList(
        &unlocked_teleport_id_list_buffer,
        &scope.gameplay.teleport_point_unlock,
    );

    const target_map_id = if (request.map_id != 0) request.map_id else scope.gameplay.map.id;
    const is_open_world = (target_map_id == scope.gameplay.map.id) or (target_map_id / 1000000000 == 100);
    const default_sp = assets.npc_lists.save_point_npc_ids[scope.gameplay.map.save_point_index];

    const born_pos_type: protobuf.gen.EnmBornPosType = if (request.teleport_id != 0)
        .ENM_BORN_TELEPORT
    else if (request.savepoint_id != 0)
        .ENM_BORN_SAVE_POINT
    else if (!is_open_world)
        .ENM_BORN_DEFAULT_POS
    else
        .ENM_BORN_SAVE_POINT;

    const readiness_savepoint: u64 = if (request.savepoint_id != 0)
        request.savepoint_id
    else if (is_open_world)
        default_sp
    else
        0;

    const readiness: protobuf.gen.SC_Map_Ready_Ntf = .{
        .map_id = target_map_id,
        .last_logout_location = .init,
        .born_pos_type = born_pos_type,
        .rotation = .{ .x = 0, .y = 0, .z = 0 },
        .current_savepoint = readiness_savepoint,
        .savepoint_id = request.savepoint_id,
        .teleport_id = request.teleport_id,
        .unlocked_savepoints = unlocked_savepoints,
        .unlocked_teleport_id_list = unlocked_teleport_id_list,
    };

    try scope.sink.send(.SC_MAP_READY_NTF, readiness);

    const response: protobuf.gen.SC_Enter_Map = .{
        .role_id = request.role_id,
        .map_id = target_map_id,
        .teleport_id = request.teleport_id,
        .map_info = .{
            .current_gametime = @backingInt(scope.gameplay.map.bits.time),
            .current_weather = scope.gameplay.map.bits.weather.toWeatherTypeInt(),
        },
        .savepoint_id = readiness_savepoint,
    };

    try scope.sink.send(.SC_ENTER_MAP, response);
}

pub fn CS_FIN_ENTER_MAP(scope: *Scope) Scope.Error!void {
    const request = try scope.command.take(protobuf.gen.CS_Fin_Enter_Map.Decoded);
    log.info("received fin enter map request: {any}", .{request});

    const base_info = buildDefaultRoleBaseInfo(scope.store.role_id);

    var unlocked_savepoints_buffer: packers.UnlockedSavepointsBuffer = undefined;
    const unlocked_savepoints = packers.packUnlockedSavepoints(
        &unlocked_savepoints_buffer,
        &scope.gameplay.save_point_unlock,
    );

    var unlocked_teleport_id_list_buffer: packers.UnlockedTeleportsBuffer = undefined;
    const unlocked_teleport_id_list = packers.packUnlockedTeleportIdList(
        &unlocked_teleport_id_list_buffer,
        &scope.gameplay.teleport_point_unlock,
    );

    const response: protobuf.gen.SC_Fin_Enter_Map = .{
        .role_id = request.role_id,
        .map_id = request.map_id,
        .role_info = .{
            .base_info = base_info,
            .map_info = .{
                .current_gametime = @backingInt(scope.gameplay.map.bits.time),
                .current_weather = scope.gameplay.map.bits.weather.toWeatherTypeInt(),
            },
            .global_conf = .{
                .satiety_limit = 100,
                .stamina_regen_max = 100,
                .stamina_regen_interval = 100,
                .max_silver_creature_cost = 100,
                .max_silver_creature_num = 1,
                .unlock_collection_range = 1,
                .launch_date = "2026-06-06T06:06:06",
                .launch_date_type = 0,
            },
        },
        .last_logout_location = .init,
        .current_savepoint = assets.npc_lists.save_point_npc_ids[scope.gameplay.map.save_point_index],
        .born_pos_type = .ENM_BORN_POSITION,
        .task_data = .init,
        .world_map_id = scope.gameplay.map.id,
        .unlocked_savepoints = unlocked_savepoints,
        .unlocked_teleport_id_list = unlocked_teleport_id_list,
    };

    try scope.sink.send(.SC_FIN_ENTER_MAP, response);
}
