const roze = @import("../roze.zig");
const protobuf = roze.protobuf;
const Scope = roze.Scope;

pub fn CS_MULTI_SHOP_GOODS(scope: *Scope) Scope.Error!void {
    try scope.sink.send(.SC_MULTI_SHOP_GOODS, @as(
        protobuf.gen.SC_Multi_Shop_Goods,
        .init,
    ));
}

pub fn CS_SHOP_GOODS(scope: *Scope) Scope.Error!void {
    const request = try scope.command.take(protobuf.gen.CS_Shop_Goods.Decoded);
    try scope.sink.send(.SC_SHOP_GOODS, @as(
        protobuf.gen.SC_Shop_Goods,
        .{
            .result = 0,
            .shop_id = request.shop_id,
        },
    ));
}
