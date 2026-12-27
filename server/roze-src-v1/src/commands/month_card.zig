const roze = @import("../roze.zig");
const protobuf = roze.protobuf;
const Scope = roze.Scope;

pub fn CS_MONTH_CARD_QUERY(scope: *Scope) Scope.Error!void {
    try scope.sink.send(.SC_MONTH_CARD_QUERY, @as(
        protobuf.gen.SC_Month_Card_Query,
        .{ .result = 0, .cards = &.{} },
    ));
}

pub fn CS_BIG_MONTH_CARD_PERIOD_REQ(scope: *Scope) Scope.Error!void {
    try scope.sink.send(.SC_BIG_MONTH_CARD_PERIOD_RSP, @as(
        protobuf.gen.SC_Big_Month_Card_Period_Rsp,
        .{ .result = 0, .period = .init },
    ));
}

pub fn CS_MONTHLY_CARD_REWARD_STATUS_REQ(scope: *Scope) Scope.Error!void {
    try scope.sink.send(.SC_MONTHLY_CARD_REWARD_STATUS_RSP, @as(
        protobuf.gen.SC_Monthly_Card_Reward_Status_RSP,
        .init,
    ));
}
