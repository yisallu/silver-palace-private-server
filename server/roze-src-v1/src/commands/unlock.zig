const roze = @import("../roze.zig");
const assets = roze.assets;
const protobuf = roze.protobuf;
const Scope = roze.Scope;

pub fn CS_UNLOCK_DATA_GET(scope: *Scope) Scope.Error!void {
    const ids = assets.full_unlock.unlock_feature_ids;
    var feature_list: [ids.len]protobuf.gen.UnlockFeatureData = undefined;

    for (&feature_list, ids) |*feature, id| {
        feature.* = .{
            .feature_id = id,
            .is_read = true,
        };
    }

    try scope.sink.send(.SC_UNLOCK_DATA_GET, @as(protobuf.gen.SC_Unlock_Data_Get, .{
        .unlock_feature_list = &feature_list,
    }));
}
