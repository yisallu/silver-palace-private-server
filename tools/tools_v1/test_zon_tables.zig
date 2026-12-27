const std = @import("std");
const tables = @import("tables");

test "validate all 15 exported 1.0.1.6 zon tables" {
    try std.testing.expect(tables.character.len == 30);
    try std.testing.expect(tables.level_up_template.len == 86);
    try std.testing.expect(tables.develop_attribute.len == 21);
    try std.testing.expect(tables.battle_attribute.len == 305);
    try std.testing.expect(tables.guide.len == 317);
    try std.testing.expect(tables.guide_platform.len == 343);
    try std.testing.expect(tables.region.len == 3);
    try std.testing.expect(tables.sub_region_config_read_target.len == 12);
    try std.testing.expect(tables.functional_npc.len == 273);
    try std.testing.expect(tables.region_progress_sheets.P_RegionProgressTable_Dayfair.len == 2);
    try std.testing.expect(tables.region_progress_sheets.P_RegionProgressTable_Four.len == 6);
    try std.testing.expect(tables.region_progress_sheets.P_RegionProgressTable_Morgue.len == 4);
    try std.testing.expect(tables.region_sequence_sheets.P_RegionSequenceTable_Dayfair.len == 42);
    try std.testing.expect(tables.region_sequence_sheets.P_RegionSequenceTable_Four.len == 107);
    try std.testing.expect(tables.region_sequence_sheets.P_RegionSequenceTable_Morgue.len == 72);

    var found_char_1504 = false;
    for (tables.character) |c| {
        if (c.id == 1504) found_char_1504 = true;
    }
    try std.testing.expect(found_char_1504);

    var found_sp_12020019 = false;
    for (tables.functional_npc) |npc| {
        if (npc.id == 12020019) {
            try std.testing.expectEqual(@as(u64, 100001001002), npc.map_id);
            try std.testing.expectEqual(@as(i32, 101), npc.type);
            found_sp_12020019 = true;
        }
    }
    try std.testing.expect(found_sp_12020019);
}
