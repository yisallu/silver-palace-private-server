const roze = @import("../roze.zig");
const protobuf = roze.protobuf;
const Scope = roze.Scope;

pub fn CS_COLLECTION_GET_LIST(scope: *Scope) Scope.Error!void {
    try scope.sink.send(.SC_COLLECTION_GET_LIST, @as(
        protobuf.gen.SC_Collection_Get_List,
        .init,
    ));
}
