const Scope = @This();
const roze = @import("roze.zig");
const Io = roze.Io;

time: Io.Timespec,
sink: roze.net.Sink,
command: roze.commands.Buffer,
gameplay: *roze.Gameplay,
asset_index: *const roze.assets.Index,
store: Store,
pak_keys: []const roze.protobuf.gen.PakKey = &.{},

pub const Error = roze.net.Sink.Error ||
    roze.commands.Buffer.Error;

pub const Store = struct {
    role_id: u64,
    gameplay_state_save_requested: bool,

    pub fn requestGameplayStateSave(store: *Store) void {
        store.gameplay_state_save_requested = true;
    }
};

pub fn healCharacterToFull(
    scope: *Scope,
    index: roze.Gameplay.Character.Index,
    refill_liquid: bool,
) Error!void {
    const character = &scope.gameplay.character;
    const bits = character.bits[index.toInt()];
    const dev_attributes = scope.asset_index.getDevelopAttributes(index);
    const max_hp = dev_attributes.maxhp *
        roze.assets.getScaleForLevel(.scale_maxhp, bits.level, bits.break_level);

    const prev_liquid: i32 = if (character.snapshots[index.toInt()].unwrap()) |snap|
        snap.permanent_liquid
    else
        0;
    const new_liquid: i32 = if (refill_liquid and prev_liquid < 1_200_000)
        1_200_000
    else
        prev_liquid;

    character.snapshots[index.toInt()] = .wrap(.{
        .hp = max_hp,
        .permanent_liquid = new_liquid,
    });

    var attr_buffer: roze.protobuf.packers.Buffer(
        roze.protobuf.packers.CharacterAttribDataBuffer,
        1,
    ) = undefined;
    var attr_list = attr_buffer.toList();

    roze.protobuf.packers.packCharacterAttribData(
        scope.asset_index,
        &attr_list,
        index,
        bits,
        character.snapshots[index.toInt()],
    );

    try scope.sink.send(.SC_OUTSIDE_ATTRIB_NTF, @as(
        roze.protobuf.gen.SC_Outside_Attrib_Ntf,
        .{ .data = attr_list.items(.data)[0] },
    ));
}

pub fn healAllCharacters(scope: *Scope, only_dead: bool) Error!bool {
    const character = &scope.gameplay.character;
    const character_team = &scope.gameplay.character_team;
    const active_characters = character_team.members[@backingInt(character_team.bits.current_team)];

    var notified: [roze.Gameplay.Character.count]bool = @splat(false);
    var changed: bool = false;

    var it = character.iterator();
    while (it.next()) |index| {
        const idx_u = index.toInt();
        const snap = character.snapshots[idx_u].unwrap() orelse continue;
        const bits = character.bits[idx_u];
        const dev_attributes = scope.asset_index.getDevelopAttributes(index);
        const max_hp = dev_attributes.maxhp *
            roze.assets.getScaleForLevel(.scale_maxhp, bits.level, bits.break_level);

        const needs_heal = if (only_dead) snap.hp <= 0 else snap.hp < max_hp;
        if (needs_heal) {
            try scope.healCharacterToFull(index, false);
            notified[idx_u] = true;
            changed = true;
        }
    }

    if (!only_dead) {
        for (active_characters) |character_index_maybe| {
            const index = character_index_maybe.unwrap() orelse continue;
            if (!notified[index.toInt()]) {
                try scope.healCharacterToFull(index, false);
                changed = true;
            }
        }
    }

    return changed;
}
