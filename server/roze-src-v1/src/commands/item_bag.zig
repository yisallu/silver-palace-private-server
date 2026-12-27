const roze = @import("../roze.zig");
const assets = roze.assets;
const protobuf = roze.protobuf;
const Gameplay = roze.Gameplay;
const Scope = roze.Scope;

pub fn CS_ITEM_BAG_GET_LIST(scope: *Scope) Scope.Error!void {
    const defs = assets.full_unlock.bag_items;
    var items_buf: [defs.len]protobuf.gen.CmdItem = undefined;

    for (&items_buf, defs) |*slot, def| {
        slot.* = .{
            .item_id = def.id,
            .item_num = def.qty,
            .is_new = false,
            .expire_time = 0,
        };
    }

    try scope.sink.send(.SC_ITEM_BAG_GET_LIST, @as(
        protobuf.gen.SC_Item_Bag_Get_List,
        .{
            .result = 0,
            .items = &items_buf,
        },
    ));
}

fn isConsumableRecoveryItem(item_id: u32) bool {
    return (item_id >= 14200000 and item_id <= 14299999) or
        (item_id >= 21200000 and item_id <= 21299999);
}

pub fn CS_ITEM_USE_COUNT(scope: *Scope) Scope.Error!void {
    var req = try scope.command.take(protobuf.gen.CS_Item_Use_Count.Decoded);

    var healed_any: bool = false;
    while (try req.params.next()) |param| {
        if (Gameplay.Character.Index.fromInstId(param)) |char_idx| {
            try scope.healCharacterToFull(char_idx, true);
            healed_any = true;
        }
    }

    // Team-wide food/recovery consumables pass empty params -> heal/revive active team.
    if (!healed_any and isConsumableRecoveryItem(req.item_id)) {
        const character_team = &scope.gameplay.character_team;
        const active_characters = character_team.members[@backingInt(character_team.bits.current_team)];
        for (active_characters) |char_maybe| {
            const char_idx = char_maybe.unwrap() orelse continue;
            try scope.healCharacterToFull(char_idx, true);
            healed_any = true;
        }
    }

    try scope.sink.send(.SC_ITEM_USE_COUNT, @as(
        protobuf.gen.SC_Item_Use_Count,
        .{
            .result = 0,
            .item_id = req.item_id,
            .success = req.item_num,
            .total = req.item_num,
        },
    ));

    errdefer comptime unreachable;
    if (healed_any) scope.store.requestGameplayStateSave();
}
