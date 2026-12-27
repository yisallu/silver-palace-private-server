const roze = @import("../roze.zig");
const protobuf = roze.protobuf;
const Gameplay = roze.Gameplay;
const Scope = roze.Scope;

const all_constellation_points: []const u32 = &.{ 1, 2, 3, 4, 5, 6 };

pub fn CS_CONSTELLATION_QUERY_REQ(scope: *Scope) Scope.Error!void {
    var elems_buf: [Gameplay.Character.count]protobuf.gen.ConstellationElem = undefined;
    var count: usize = 0;

    var it = scope.gameplay.character.iterator();
    while (it.next()) |index| {
        elems_buf[count] = .{
            .unique_id = index.toInstId(),
            .points = all_constellation_points,
        };
        count += 1;
    }

    try scope.sink.send(.SC_CONSTELLATION_QUERY_RSP, @as(
        protobuf.gen.SC_Constellation_Query_Rsp,
        .{
            .result = 0,
            .constellation_elems = elems_buf[0..count],
        },
    ));
}

pub fn CS_CONSTELLATION_ACTIVE_REQ(scope: *Scope) Scope.Error!void {
    const req = try scope.command.take(protobuf.gen.CS_Constellation_Active_Req.Decoded);
    try scope.sink.send(.SC_CONSTELLATION_ACTIVE_RSP, @as(
        protobuf.gen.SC_Constellation_Active_Rsp,
        .{
            .result = 0,
            .constellation_elem = .{
                .unique_id = req.unique_id,
                .points = all_constellation_points,
            },
        },
    ));
}
