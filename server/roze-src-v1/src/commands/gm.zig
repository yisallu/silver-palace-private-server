const std = @import("std");

const roze = @import("../roze.zig");
const protobuf = roze.protobuf;
const Scope = roze.Scope;

const log = std.log.scoped(.@"roze::commands::gm");

pub fn CS_REQ_GM(scope: *Scope) Scope.Error!void {
    const request = try scope.command.take(protobuf.gen.CSReqGM.Decoded);

    log.info("gm command received: {s}", .{request.cmd});

    try scope.sink.send(.CS_NOTIFY_GM_TEXT, @as(
        protobuf.gen.CSNotifyGMText,
        .{ .text = "GM command accepted by roze." },
    ));
}
