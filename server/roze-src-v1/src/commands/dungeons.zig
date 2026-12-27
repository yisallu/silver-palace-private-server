const std = @import("std");
const roze = @import("../roze.zig");
const assets = roze.assets;
const protobuf = roze.protobuf;
const Scope = roze.Scope;

const log = std.log.scoped(.@"roze::commands::dungeons");

var active_dungeon_id: u64 = 0;
var active_continuous_times: u32 = 1;
var active_play_id: u64 = 1;

pub fn CS_DUNGEONS_FULL_DATA(scope: *Scope) Scope.Error!void {
    const group_ids = assets.full_unlock.dungeon_group_ids;
    var groups_buf: [group_ids.len]protobuf.gen.OneDungeonsGroupState = undefined;
    for (&groups_buf, group_ids) |*slot, gid| {
        slot.* = .{
            .dungeons_group_id = gid,
            .state = @backingInt(protobuf.gen.EnmDungeonsGroupState.EDGS_UNLOCK),
        };
    }

    try scope.sink.send(
        .SC_DUNGEONS_FULL_DATA,
        @as(protobuf.gen.SC_Dungeons_Full_Data, .{
            .result = 0,
            .data = .{
                .common_data = .init,
                .horde_data = .init,
                .wait_reward_data = .init,
                .group_state_data = .{ .list = &groups_buf },
                .select_reward_data = .init,
            },
        }),
    );
}

pub fn CS_DUNGEONS_ENTER(scope: *Scope) Scope.Error!void {
    const req = try scope.command.take(protobuf.gen.CS_Dungeons_Enter.Decoded);
    // Special client-side Roze control commands:
    //   continuous_times == 9998 -> native TravelToTeleportPoint(dungeons_id)
    //   continuous_times == 9997 -> native safe return to open world
    if (req.continuous_times == 9998 or req.continuous_times == 9997) {
        log.info("roze control via dungeon enter: id={d} mode={d}", .{
            req.dungeons_id,
            req.continuous_times,
        });
        try scope.sink.send(.SC_DUNGEONS_ENTER, @as(protobuf.gen.SC_Dungeons_Enter, .{
            .result = 0,
            .dungeons_id = req.dungeons_id,
            .continuous_times = req.continuous_times,
        }));
        return;
    }

    active_dungeon_id = req.dungeons_id;
    active_continuous_times = if (req.continuous_times == 0) 1 else req.continuous_times;
    active_play_id +%= 1;

    log.info("entering dungeon/boss id={d} times={d} play_id={d}", .{
        active_dungeon_id,
        active_continuous_times,
        active_play_id,
    });

    const healed = try scope.healAllCharacters(true);
    if (healed) scope.store.requestGameplayStateSave();

    try scope.sink.send(.SC_DUNGEONS_ENTER, @as(protobuf.gen.SC_Dungeons_Enter, .{
        .result = 0,
        .dungeons_id = active_dungeon_id,
        .continuous_times = active_continuous_times,
    }));
}

pub fn CS_DUNGEONS_ENTER_ALREADY(scope: *Scope) Scope.Error!void {
    log.info("dungeon enter already: id={d} play_id={d}", .{ active_dungeon_id, active_play_id });
    try scope.sink.send(.SC_DUNGEONS_ENTER_ALREADY, @as(protobuf.gen.SC_Dungeons_Enter_Already, .{
        .result = 0,
        .cur_system = .EST_DUNGEONS,
        .dungeons_info = .{
            .dungeons_id = @truncate(active_dungeon_id),
            .battle_id = 0,
            .play_id = active_play_id,
            .continuous_times = active_continuous_times,
        },
        .abyss_info = .init,
    }));
}

pub fn CS_DUNGEONS_FINISH(scope: *Scope) Scope.Error!void {
    const req = try scope.command.take(protobuf.gen.CS_Dungeons_Finish.Decoded);
    log.info("dungeon finish: id={d} victory={} leave={} replay={}", .{
        req.dungeons_id,
        req.victory,
        req.leave,
        req.replay,
    });
    try scope.sink.send(.SC_DUNGEONS_FINISH, @as(protobuf.gen.SC_Dungeons_Finish, .{
        .result = 0,
        .reward_list = &.{},
        .horde_data = .init,
        .team_lv_before = 80,
        .team_lv_after = 80,
        .continuous_times = active_continuous_times,
        .remain_count = 99,
    }));
}

pub fn CS_DUNGEONS_REPLAY(scope: *Scope) Scope.Error!void {
    const req = try scope.command.take(protobuf.gen.CS_Dungeons_Replay.Decoded);
    if (req.dungeons_id != 0) active_dungeon_id = req.dungeons_id;
    active_play_id +%= 1;

    const healed = try scope.healAllCharacters(false);
    if (healed) scope.store.requestGameplayStateSave();

    try scope.sink.send(.SC_DUNGEONS_REPLAY, @as(protobuf.gen.SC_Dungeons_Replay, .{
        .result = 0,
        .dungeons_id = active_dungeon_id,
        .play_id = active_play_id,
    }));
}

pub fn CS_DUNGEONS_SELECT_REWARD_REQ(scope: *Scope) Scope.Error!void {
    const req = try scope.command.take(protobuf.gen.CS_Dungeons_Select_Reward_Req.Decoded);
    try scope.sink.send(.SC_DUNGEONS_SELECT_REWARD_RSP, @as(protobuf.gen.SC_Dungeons_Select_Reward_Rsp, .{
        .result = 0,
        .dungeons_id = req.dungeons_id,
        .select_drop_id = req.select_drop_id,
        .continuous_times = if (req.continuous_times == 0) 1 else req.continuous_times,
    }));
}

pub fn CS_DUNGEONS_CURRENT_DATA(scope: *Scope) Scope.Error!void {
    const req = try scope.command.take(protobuf.gen.CS_Dungeons_Current_Data.Decoded);
    const info: protobuf.gen.DungeonsCurrentData = if (req.info) |inf| .{
        .dungeons_id = if (inf.dungeons_id != 0) inf.dungeons_id else @truncate(active_dungeon_id),
        .battle_id = inf.battle_id,
        .play_id = active_play_id,
        .continuous_times = active_continuous_times,
    } else .{
        .dungeons_id = @truncate(active_dungeon_id),
        .battle_id = 0,
        .play_id = active_play_id,
        .continuous_times = active_continuous_times,
    };
    try scope.sink.send(.SC_DUNGEONS_CURRENT_DATA, @as(protobuf.gen.SC_Dungeons_Current_Data, .{
        .result = 0,
        .info = info,
    }));
}

pub fn CS_DUNGEONS_GROUP_UNLOCK_REQ(scope: *Scope) Scope.Error!void {
    const req = try scope.command.take(protobuf.gen.CS_Dungeons_Group_Unlock_Req.Decoded);
    try scope.sink.send(.SC_DUNGEONS_GROUP_UNLOCK_RSP, @as(protobuf.gen.SC_Dungeons_Group_Unlock_Rsp, .{
        .result = 0,
        .dungeons_group_id = req.dungeons_group_id,
    }));
}

pub fn CS_DUNGEONS_SWEEP_REQ(scope: *Scope) Scope.Error!void {
    const req = try scope.command.take(protobuf.gen.CS_Dungeons_Sweep_Req.Decoded);
    try scope.sink.send(.SC_DUNGEONS_SWEEP_RSP, @as(protobuf.gen.SC_Dungeons_Sweep_Rsp, .{
        .result = 0,
        .dungeons_id = req.dungeons_id,
        .remain_count = 99,
        .reward_list = &.{},
    }));
}
