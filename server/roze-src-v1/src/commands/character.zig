const roze = @import("../roze.zig");
const assets = roze.assets;
const ext_save = roze.ext_save;
const protobuf = roze.protobuf;
const Gameplay = roze.Gameplay;
const Scope = roze.Scope;

pub fn CS_REQ_CHARACTER_LIST(scope: *Scope) Scope.Error!void {
    ext_save.ensureInitialized();
    var characters_buf: [Gameplay.Character.count]protobuf.gen.CharacterData = undefined;
    var count: u32 = 0;

    const claimed_breaks: []const u32 = &.{ 1, 2, 3, 4, 5, 6 };

    var it = scope.gameplay.character.iterator();
    while (it.next()) |index| {
        const bits = scope.gameplay.character.bits[index.toInt()];

        characters_buf[count] = .{
            .level = bits.level.toInt(),
            .exp = bits.exp.toInt(),
            .break_level = bits.break_level.toInt(),
            .inst_id = index.toInstId(),
            .character_id = @backingInt(index.toId()),
            .motive_uniq_id = @backingInt(scope.gameplay.character.motives[index.toInt()]),
            .claimed_break_lvs = claimed_breaks,
            .skin_id = ext_save.state.char_skin_ids[index.toInt()],
        };

        count += 1;
    }

    try scope.sink.send(.SC_RES_CHARACTER_LIST, @as(protobuf.gen.SC_Character_List_Rsp, .{
        .list = characters_buf[0..count],
        .unlocked_skin_ids = assets.full_unlock.character_skin_ids,
    }));
}

pub fn CS_CHARACTER_CHANGE_SKIN_REQ(scope: *Scope) Scope.Error!void {
    ext_save.ensureInitialized();
    const req = try scope.command.take(protobuf.gen.CS_Character_Change_Skin_Req.Decoded);
    if (Gameplay.Character.Index.fromInstId(req.inst_id)) |idx| {
        ext_save.state.char_skin_ids[idx.toInt()] = req.skin_id;
        ext_save.save();
    }
    try scope.sink.send(.SC_CHARACTER_CHANGE_SKIN_RSP, @as(protobuf.gen.SC_Character_Change_Skin_Rsp, .{
        .result = 0,
        .inst_id = req.inst_id,
        .skin_id = req.skin_id,
    }));
}

pub fn CS_CHARACTER_HEAL_REQ(scope: *Scope) Scope.Error!void {
    _ = try scope.healAllCharacters(false);

    try scope.sink.send(.SC_CHARACTER_HEAL_RES, @as(protobuf.gen.SC_Character_Heal_Res, .init));

    errdefer comptime unreachable;
    scope.store.requestGameplayStateSave();
}

pub fn CS_CHARACTER_GUIDE_BOOK_REQ(scope: *Scope) Scope.Error!void {
    try scope.sink.send(.SC_CHARACTER_GUIDE_BOOK_RSP, @as(
        protobuf.gen.SC_Character_Guide_Book_Rsp,
        .init,
    ));
}

pub fn CS_CHARACTER_OVERRIDE_LIST_REQ(scope: *Scope) Scope.Error!void {
    try scope.sink.send(.SC_CHARACTER_OVERRIDE_LIST_RSP, @as(
        protobuf.gen.SC_Character_Override_List_Rsp,
        .init,
    ));
}
