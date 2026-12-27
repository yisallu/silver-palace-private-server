const roze = @import("../roze.zig");
const assets = roze.assets;
const protobuf = roze.protobuf;
const Gameplay = roze.Gameplay;
const Scope = roze.Scope;

pub fn CS_TALENT_QUERY(scope: *Scope) Scope.Error!void {
    const node_defs = assets.full_unlock.maxed_talent_nodes;
    var shared_nodes: [node_defs.len]protobuf.gen.TalentNodeInfo = undefined;
    for (&shared_nodes, node_defs) |*slot, def| {
        slot.* = .{
            .node_id = def.node_id,
            .level = def.level,
            .extra_level = 0,
        };
    }

    var infos_buf: [Gameplay.Character.count]protobuf.gen.TalentInfo = undefined;
    var count: usize = 0;

    var it = scope.gameplay.character.iterator();
    while (it.next()) |index| {
        infos_buf[count] = .{
            .inst_id = index.toInstId(),
            .nodes = &shared_nodes,
        };
        count += 1;
    }

    try scope.sink.send(.SC_TALENT_QUERY, @as(
        protobuf.gen.SC_Talent_Query,
        .{
            .result = 0,
            .infos = infos_buf[0..count],
        },
    ));
}
