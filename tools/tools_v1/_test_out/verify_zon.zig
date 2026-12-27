const std = @import("std");
pub const P_Character = struct {
    id: u32, identity_type: i32, element_type: i32, rare_type: i32,
    develop_attribute_id: u32, fixed_attribute_id: u32, break_up_template_id: u32,
    awaken_item_id: u32, init_silver_creature: ?u32 = null,
};
const chars: []const P_Character = @import("p_charactertable.zon");
test "parse zon" {
    try std.testing.expectEqual(@as(usize, 2), chars.len);
    try std.testing.expectEqual(@as(u32, 101), chars[0].id);
    try std.testing.expectEqual(@as(?u32, null), chars[0].init_silver_creature);
    try std.testing.expectEqual(@as(u32, 1504), chars[1].id);
    try std.testing.expectEqual(@as(?u32, 2001), chars[1].init_silver_creature);
}