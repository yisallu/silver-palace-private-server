const roze = @import("../roze.zig");
const protobuf = roze.protobuf;
const Gameplay = roze.Gameplay;
const Scope = roze.Scope;

pub fn CS_WANTED_TALENT_REQ(scope: *Scope) Scope.Error!void {
    try scope.sink.send(.SC_WANTED_TALENT_RSP, @as(
        protobuf.gen.SC_Wanted_Talent_Rsp,
        .init,
    ));
}

pub fn CS_WANTED_REVIVE_REQ(scope: *Scope) Scope.Error!void {
    var req = try scope.command.take(protobuf.gen.CS_Wanted_Revive_Req.Decoded);
    var revived_any: bool = false;

    while (try req.character_uids.next()) |uid| {
        if (Gameplay.Character.Index.fromInstId(uid)) |char_idx| {
            try scope.healCharacterToFull(char_idx, false);
            revived_any = true;
        }
    }

    if (!revived_any) {
        revived_any = try scope.healAllCharacters(true);
    }

    try scope.sink.send(.SC_WANTED_REVIVE_RES, @as(
        protobuf.gen.SC_Wanted_Revive_Res,
        .{
            .result = 0,
            .revive_count = 1,
        },
    ));

    errdefer comptime unreachable;
    if (revived_any) scope.store.requestGameplayStateSave();
}
