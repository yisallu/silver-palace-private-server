//! Zero-copy and zero-allocation JSON parsing with support for unknown fields,
//! nested object/array skipping, default values, optionals, booleans, and integers.
const std = @import("std");
const mem = std.mem;
const assert = std.debug.assert;

pub const ParseError = UnescapeError || error{
    UnexpectedField,
    UnexpectedToken,
    MissingFields,
    TrailingGarbage,
    InvalidNumber,
};

/// Parses `source` as a JSON object, mapping its fields to `Struct`.
/// Unknown JSON fields (including nested objects/arrays/primitives) are skipped.
/// Struct fields with default values are pre-initialized and optional in JSON.
/// Strings are not copied and are unescaped in-place.
pub fn parse(comptime Struct: type, source: [:0]u8) ParseError!Struct {
    const struct_info = @typeInfo(Struct).@"struct";
    const Field = std.meta.FieldEnum(Struct);
    var set_fields: [struct_info.field_names.len]bool = @splat(false);
    var result: Struct = undefined;

    inline for (struct_info.field_names, struct_info.field_types, struct_info.field_attrs, 0..) |fname, FType, fattrs, idx| {
        if (fattrs.defaultValue(FType)) |def_val| {
            @field(result, fname) = def_val;
            set_fields[idx] = true;
        }
    }

    var t: Tokenizer = .init(source);

    if (t.next().kind != .open_curly)
        return error.UnexpectedToken;

    var first = true;
    while (true) {
        const token = t.next();
        switch (token.kind) {
            .close_curly => {
                if (first) break;
                return error.UnexpectedToken; // trailing comma
            },
            .string => {
                if (t.next().kind != .colon)
                    return error.UnexpectedToken;

                const field_name = try unescape(source[token.start..token.end]);
                if (std.meta.stringToEnum(Field, field_name)) |active_field| {
                    switch (active_field) {
                        inline else => |field_comptime| {
                            const field_tag = @tagName(field_comptime);
                            const FieldType = @FieldType(Struct, field_tag);
                            @field(result, field_tag) = try parseFieldValue(FieldType, source, &t);
                            set_fields[@backingInt(field_comptime)] = true;
                        },
                    }
                } else {
                    try skipValue(&t);
                }
            },
            else => return error.UnexpectedToken,
        }

        first = false;
        switch (t.next().kind) {
            .close_curly => break,
            .comma => continue,
            else => return error.UnexpectedToken,
        }
    }

    for (set_fields) |field_is_set|
        if (!field_is_set) return error.MissingFields;

    if (t.next().kind != .eof) return error.TrailingGarbage;

    return result;
}

fn parseFieldValue(comptime T: type, source: [:0]u8, t: *Tokenizer) ParseError!T {
    switch (@typeInfo(T)) {
        .optional => |opt| {
            const saved_pos = t.position;
            const tok = t.next();
            if (tok.kind == .null_lit) return null;
            t.position = saved_pos;
            return try parseFieldValue(opt.child, source, t);
        },
        .bool => {
            return switch (t.next().kind) {
                .true_lit => true,
                .false_lit => false,
                else => error.UnexpectedToken,
            };
        },
        .int => {
            const tok = t.next();
            switch (tok.kind) {
                .number => {
                    const raw = source[tok.start..tok.end];
                    return std.fmt.parseInt(T, raw, 10) catch error.InvalidNumber;
                },
                .string => {
                    const unescaped_str = try unescape(source[tok.start..tok.end]);
                    return std.fmt.parseInt(T, unescaped_str, 10) catch error.InvalidNumber;
                },
                else => return error.UnexpectedToken,
            }
        },
        .pointer => |ptr| {
            if (ptr.size == .slice and ptr.child == u8) {
                const tok = t.next();
                if (tok.kind != .string) return error.UnexpectedToken;
                const value_unescaped = try unescape(source[tok.start..tok.end]);
                return value_unescaped;
            }
            @compileError("unsupported pointer field type in json.parse: " ++ @typeName(T));
        },
        .@"struct" => {
            return try parseNestedStruct(T, source, t);
        },
        else => @compileError("unsupported field type in json.parse: " ++ @typeName(T)),
    }
}

fn parseNestedStruct(comptime Struct: type, source: [:0]u8, t: *Tokenizer) ParseError!Struct {
    const struct_info = @typeInfo(Struct).@"struct";
    const Field = std.meta.FieldEnum(Struct);
    var set_fields: [struct_info.field_names.len]bool = @splat(false);
    var result: Struct = undefined;

    inline for (struct_info.field_names, struct_info.field_types, struct_info.field_attrs, 0..) |fname, FType, fattrs, idx| {
        if (fattrs.defaultValue(FType)) |def_val| {
            @field(result, fname) = def_val;
            set_fields[idx] = true;
        }
    }

    if (t.next().kind != .open_curly)
        return error.UnexpectedToken;

    var first = true;
    while (true) {
        const token = t.next();
        switch (token.kind) {
            .close_curly => {
                if (first) break;
                return error.UnexpectedToken;
            },
            .string => {
                if (t.next().kind != .colon)
                    return error.UnexpectedToken;

                const field_name = try unescape(source[token.start..token.end]);
                if (std.meta.stringToEnum(Field, field_name)) |active_field| {
                    switch (active_field) {
                        inline else => |field_comptime| {
                            const field_tag = @tagName(field_comptime);
                            const FieldType = @FieldType(Struct, field_tag);
                            @field(result, field_tag) = try parseFieldValue(FieldType, source, t);
                            set_fields[@backingInt(field_comptime)] = true;
                        },
                    }
                } else {
                    try skipValue(t);
                }
            },
            else => return error.UnexpectedToken,
        }

        first = false;
        switch (t.next().kind) {
            .close_curly => break,
            .comma => continue,
            else => return error.UnexpectedToken,
        }
    }

    for (set_fields) |field_is_set|
        if (!field_is_set) return error.MissingFields;

    return result;
}

fn skipValue(t: *Tokenizer) ParseError!void {
    const tok = t.next();
    switch (tok.kind) {
        .string, .number, .true_lit, .false_lit, .null_lit => return,
        .open_curly => {
            var first = true;
            while (true) {
                const key_tok = t.next();
                switch (key_tok.kind) {
                    .close_curly => {
                        if (first) return;
                        return error.UnexpectedToken;
                    },
                    .string => {
                        if (t.next().kind != .colon) return error.UnexpectedToken;
                        try skipValue(t);
                    },
                    else => return error.UnexpectedToken,
                }
                first = false;
                switch (t.next().kind) {
                    .close_curly => return,
                    .comma => continue,
                    else => return error.UnexpectedToken,
                }
            }
        },
        .open_bracket => {
            var first = true;
            while (true) {
                const saved_pos = t.position;
                const elem_tok = t.next();
                if (elem_tok.kind == .close_bracket) {
                    if (first) return;
                    return error.UnexpectedToken;
                }
                t.position = saved_pos;
                try skipValue(t);
                first = false;
                switch (t.next().kind) {
                    .close_bracket => return,
                    .comma => continue,
                    else => return error.UnexpectedToken,
                }
            }
        },
        else => return error.UnexpectedToken,
    }
}

test parse {
    const Struct = struct {
        red: [:0]const u8,
        reversed: [:0]const u8,
        extra: [:0]u8,
    };

    const Extra = struct {
        doro: [:0]const u8,
    };

    const source =
        \\{
        \\    "red": "rose",
        \\    "reversed": "rooms",
        \\    "extra": "{\n\t\"doro\": \":red_rose_doro:\"\n}"
        \\}
    ;

    var source_mut: [source.len:0]u8 = source.*;

    const @"struct" = try parse(Struct, &source_mut);
    try std.testing.expectEqualSlices(u8, @"struct".red, "rose");
    try std.testing.expectEqualSlices(u8, @"struct".reversed, "rooms");

    const extra = try parse(Extra, @"struct".extra);
    try std.testing.expectEqualSlices(u8, extra.doro, ":red_rose_doro:");
}

test "parse skips unknown fields, supports defaults, optionals, numbers, bools, and nested structs" {
    const Nested = struct {
        account: []const u8,
        password: []const u8 = "",
    };
    const Payload = struct {
        platform: []const u8 = "windows",
        appId: []const u8,
        count: u32 = 0,
        active: bool = false,
        optionalTag: ?[]const u8 = null,
        missingDefault: []const u8 = "fallback",
        nested: Nested,
    };

    const source =
        \\{
        \\    "unknownStr": "ignore\/me",
        \\    "unknownNum": -123.45e+6,
        \\    "unknownBool": true,
        \\    "unknownNull": null,
        \\    "unknownArr": [1, "two", {"three": [false, null]}, []],
        \\    "unknownObj": {"a": 1, "b": {"c": "d"}},
        \\    "appId": "10001",
        \\    "count": 42,
        \\    "active": true,
        \\    "optionalTag": null,
        \\    "nested": {"account": "user@roze.local", "extraIgnored": [1, 2, 3]}
        \\}
    ;

    var source_mut: [source.len:0]u8 = source.*;
    const parsed = try parse(Payload, &source_mut);
    try std.testing.expectEqualSlices(u8, "windows", parsed.platform);
    try std.testing.expectEqualSlices(u8, "10001", parsed.appId);
    try std.testing.expectEqual(@as(u32, 42), parsed.count);
    try std.testing.expectEqual(true, parsed.active);
    try std.testing.expect(parsed.optionalTag == null);
    try std.testing.expectEqualSlices(u8, "fallback", parsed.missingDefault);
    try std.testing.expectEqualSlices(u8, "user@roze.local", parsed.nested.account);
    try std.testing.expectEqualSlices(u8, "", parsed.nested.password);
}

const Token = struct {
    kind: Kind,
    start: u32,
    end: u32,

    const Kind = enum {
        open_curly,
        close_curly,
        open_bracket,
        close_bracket,
        comma,
        colon,
        string,
        number,
        true_lit,
        false_lit,
        null_lit,
        eof,
        invalid,
    };
};

const Tokenizer = struct {
    slice: []u8,
    position: u32,

    fn init(sentineled: [:0]u8) Tokenizer {
        return .{
            .slice = mem.absorbSentinel(sentineled),
            .position = 0,
        };
    }

    fn consumeKeyword(t: *Tokenizer, keyword: []const u8, kind: Token.Kind, start: u32) Token {
        const rem = t.slice[start..];
        if (rem.len >= keyword.len + 1 and mem.eql(u8, rem[0..keyword.len], keyword)) {
            const next_ch = rem[keyword.len];
            if (!isNumberOrIdentChar(next_ch)) {
                t.position = start + @as(u32, @intCast(keyword.len));
                return .{ .kind = kind, .start = start, .end = t.position };
            }
        }
        return .{ .kind = .invalid, .start = start, .end = start };
    }

    fn isNumberOrIdentChar(c: u8) bool {
        return std.ascii.isAlphanumeric(c) or c == '_' or c == '.' or c == '+' or c == '-';
    }

    fn next(t: *Tokenizer) Token {
        while (true) {
            switch (t.slice[t.position]) {
                ' ', '\n', '\r', '\t' => t.position += 1,
                else => break,
            }
        }

        const start = t.position;
        var token: Token = .{
            .kind = .invalid,
            .start = start,
            .end = start,
        };

        switch (t.slice[t.position]) {
            0 => token.kind = .eof,
            '{' => {
                t.position += 1;
                token.kind = .open_curly;
                token.end = t.position;
            },
            '}' => {
                t.position += 1;
                token.kind = .close_curly;
                token.end = t.position;
            },
            '[' => {
                t.position += 1;
                token.kind = .open_bracket;
                token.end = t.position;
            },
            ']' => {
                t.position += 1;
                token.kind = .close_bracket;
                token.end = t.position;
            },
            ',' => {
                t.position += 1;
                token.kind = .comma;
                token.end = t.position;
            },
            ':' => {
                t.position += 1;
                token.kind = .colon;
                token.end = t.position;
            },
            '"' => {
                t.position += 1;
                while (true) {
                    switch (t.slice[t.position]) {
                        0 => {
                            token.kind = .invalid;
                            return token;
                        },
                        '"' => {
                            t.position += 1;
                            token.kind = .string;
                            token.end = t.position;
                            return token;
                        },
                        '\\' => {
                            t.position += 1;
                            if (t.slice[t.position] == 0) {
                                token.kind = .invalid;
                                return token;
                            }
                            t.position += 1;
                        },
                        else => t.position += 1,
                    }
                }
            },
            't' => return t.consumeKeyword("true", .true_lit, start),
            'f' => return t.consumeKeyword("false", .false_lit, start),
            'n' => return t.consumeKeyword("null", .null_lit, start),
            '-', '0'...'9' => {
                t.position += 1;
                while (true) {
                    const c = t.slice[t.position];
                    switch (c) {
                        '0'...'9', '.', 'e', 'E', '+', '-' => t.position += 1,
                        else => break,
                    }
                }
                token.kind = .number;
                token.end = t.position;
            },
            else => {
                token.kind = .invalid;
            },
        }

        return token;
    }
};

pub const UnescapeError = error{UnexpectedEscapeSequence};

/// Unescapes and sentinels `escaped` in-place
fn unescape(escaped: []u8) UnescapeError![:0]u8 {
    const unescaped = escaped;
    var unescaped_i: usize = 0;
    var escaped_i: usize = 0;

    assert(escaped[escaped_i] == '"');
    escaped_i += 1;

    while (true) {
        switch (escaped[escaped_i]) {
            '\\' => {
                escaped_i += 1;
                switch (escaped[escaped_i]) {
                    'n' => {
                        unescaped[unescaped_i] = '\n';
                        unescaped_i += 1;
                        escaped_i += 1;
                    },
                    'r' => {
                        unescaped[unescaped_i] = '\r';
                        unescaped_i += 1;
                        escaped_i += 1;
                    },
                    't' => {
                        unescaped[unescaped_i] = '\t';
                        unescaped_i += 1;
                        escaped_i += 1;
                    },
                    'b' => {
                        unescaped[unescaped_i] = 0x08;
                        unescaped_i += 1;
                        escaped_i += 1;
                    },
                    'f' => {
                        unescaped[unescaped_i] = 0x0c;
                        unescaped_i += 1;
                        escaped_i += 1;
                    },
                    '"' => {
                        unescaped[unescaped_i] = '"';
                        unescaped_i += 1;
                        escaped_i += 1;
                    },
                    '\\' => {
                        unescaped[unescaped_i] = '\\';
                        unescaped_i += 1;
                        escaped_i += 1;
                    },
                    '/' => {
                        unescaped[unescaped_i] = '/';
                        unescaped_i += 1;
                        escaped_i += 1;
                    },
                    'u' => {
                        if (escaped_i + 5 >= escaped.len)
                            return error.UnexpectedEscapeSequence;
                        const hex = escaped[escaped_i + 1 .. escaped_i + 5];
                        const codepoint = std.fmt.parseInt(u21, hex, 16) catch
                            return error.UnexpectedEscapeSequence;
                        var utf8_buf: [4]u8 = undefined;
                        const len = std.unicode.utf8Encode(codepoint, &utf8_buf) catch
                            return error.UnexpectedEscapeSequence;
                        @memcpy(unescaped[unescaped_i..][0..len], utf8_buf[0..len]);
                        unescaped_i += len;
                        escaped_i += 5;
                    },
                    else => return error.UnexpectedEscapeSequence,
                }
            },
            '"' => {
                escaped_i += 1;
                assert(escaped_i == escaped.len);
                break;
            },
            else => |char| {
                unescaped[unescaped_i] = char;
                unescaped_i += 1;
                escaped_i += 1;
            },
        }
    }

    assert(unescaped_i < escaped.len);

    // Sentinel it so we can parse it if it's a nested json.
    unescaped[unescaped_i] = 0;
    return @ptrCast(unescaped[0..unescaped_i]);
}

test Tokenizer {
    try testTokenizer("{}", &.{ .open_curly, .close_curly });
    try testTokenizer(
        \\{"red": "rose"}
    , &.{ .open_curly, .string, .colon, .string, .close_curly });
    try testTokenizer(
        \\{
        \\    "red\t\n": "roze\r\n",
        \\    "\"reversed\"": "\\rooms"
        \\}
    , &.{ .open_curly, .string, .colon, .string, .comma, .string, .colon, .string, .close_curly });
    try testTokenizer(
        \\{"arr": [123, true, false, null]}
    , &.{ .open_curly, .string, .colon, .open_bracket, .number, .comma, .true_lit, .comma, .false_lit, .comma, .null_lit, .close_bracket, .close_curly });
}

fn testTokenizer(comptime source: [:0]const u8, expected_kinds: []const Token.Kind) !void {
    var source_mut: [source.len:0]u8 = source[0..source.len].*;
    var t: Tokenizer = .init(&source_mut);
    var i: usize = 0;

    while (i < expected_kinds.len) : (i += 1) {
        const token = t.next();
        try std.testing.expectEqual(expected_kinds[i], token.kind);
    }

    try std.testing.expectEqual(.eof, t.next().kind);
}

test unescape {
    try testUnescape("\\r", "\r");
    try testUnescape("\\\\n", "\\n");
    try testUnescape("http:\\/\\/127.0.0.1:30001\\/api", "http://127.0.0.1:30001/api");
    try testUnescape("\\u0041\\u0042", "AB");
    try testUnescape(
        \\{\n    \"red\": \"rose\"\n}
    ,
        \\{
        \\    "red": "rose"
        \\}
    );
}

fn testUnescape(comptime escaped: []const u8, expected_unescaped: []const u8) !void {
    var escaped_mut: [escaped.len + 2]u8 = undefined;
    escaped_mut[0] = '"';
    @memcpy(escaped_mut[1..][0..escaped.len], escaped);
    escaped_mut[escaped.len + 1] = '"';

    const unescaped = try unescape(&escaped_mut);
    try std.testing.expectEqualSlices(u8, expected_unescaped, unescaped);
}
