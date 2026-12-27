import os
import re
import struct
import subprocess

TDIR = r"D:\SilverPalace\tools_v1\unpacked_tables\SilverPalace\Content\TableData\Binary\Client"
OUT_DIR = r"D:\SilverPalace\tools_v1\tables_out"
os.makedirs(OUT_DIR, exist_ok=True)

def decode_varint(buf, pos):
    val = 0
    shift = 0
    while True:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7

def unpack_publicmessage(data):
    pos = 0
    msg_proto = b""
    body = b""
    basetypes = []
    while pos < len(data):
        tag, pos = decode_varint(data, pos)
        field_num = tag >> 3
        wire_type = tag & 7
        assert wire_type == 2, f"unexpected wire_type {wire_type}"
        ln, pos = decode_varint(data, pos)
        chunk = data[pos : pos + ln]
        pos += ln
        if field_num == 1:
            msg_proto = chunk
        elif field_num == 2:
            body = chunk
        elif field_num == 3:
            basetypes.append(chunk.decode("utf-8"))
    return msg_proto.decode("utf-8"), body, basetypes

def parse_proto2_schema(proto_txt):
    # Find the main row message (not StringList_* and not *_ARRAY)
    # Remove comments /* ... */
    clean = re.sub(r"/\*.*?\*/", "", proto_txt, flags=re.S)
    # Remove nested message StringList_... { ... }
    clean = re.sub(r"message\s+StringList_\w+\s*\{[^}]*\}", "", clean)
    m = re.search(r"message\s+(\w+)\s*\{([^}]*)\}", clean)
    assert m, f"Cannot parse proto2: {proto_txt}"
    msg_name = m.group(1)
    fields_txt = m.group(2)
    fields = {}
    for fm in re.finditer(r"(optional|repeated)\s+(\w+)\s+(\w+)\s*=\s*(\d+)\s*;", fields_txt):
        label, ftype, fname, fnum = fm.group(1), fm.group(2), fm.group(3), int(fm.group(4))
        fields[fnum] = (label, ftype, fname)
    return msg_name, fields

def decode_string_list(buf):
    pos = 0
    items = []
    while pos < len(buf):
        tag, pos = decode_varint(buf, pos)
        assert (tag >> 3) == 1 and (tag & 7) == 2
        ln, pos = decode_varint(buf, pos)
        items.append(buf[pos : pos + ln].decode("utf-8", errors="replace"))
        pos += ln
    return items

def decode_scalar(ftype, wire_type, raw):
    if ftype in ("uint32", "uint64"):
        return raw
    elif ftype == "int32":
        if raw >= (1 << 63):
            raw -= (1 << 64)
        if raw >= (1 << 31):
            raw -= (1 << 32)
        return int(raw)
    elif ftype == "int64":
        if raw >= (1 << 63):
            raw -= (1 << 64)
        return int(raw)
    elif ftype == "bool":
        return bool(raw)
    elif ftype == "float":
        return struct.unpack("<f", raw)[0]
    elif ftype == "double":
        return struct.unpack("<d", raw)[0]
    elif ftype in ("bytes", "string"):
        return raw.decode("utf-8", errors="replace")
    elif ftype.startswith("StringList_"):
        return decode_string_list(raw)
    else:
        raise ValueError(f"Unsupported proto type {ftype}")

def decode_row(buf, fields):
    pos = 0
    row = {}
    for fnum, (label, ftype, fname) in fields.items():
        if label == "repeated":
            row[fname] = []
    while pos < len(buf):
        tag, pos = decode_varint(buf, pos)
        fnum = tag >> 3
        wtype = tag & 7
        if wtype == 0:
            raw, pos = decode_varint(buf, pos)
        elif wtype == 5:
            raw = buf[pos : pos + 4]
            pos += 4
        elif wtype == 1:
            raw = buf[pos : pos + 8]
            pos += 8
        elif wtype == 2:
            ln, pos = decode_varint(buf, pos)
            raw = buf[pos : pos + ln]
            pos += ln
        else:
            raise ValueError(f"Unknown wire type {wtype}")

        if fnum not in fields:
            continue
        label, ftype, fname = fields[fnum]
        # Handle packed repeated numeric fields!
        if label == "repeated" and wtype == 2 and ftype in ("uint32", "uint64", "int32", "int64", "bool", "float", "double"):
            p2 = 0
            while p2 < len(raw):
                if ftype == "float":
                    v = struct.unpack("<f", raw[p2 : p2 + 4])[0]
                    p2 += 4
                elif ftype == "double":
                    v = struct.unpack("<d", raw[p2 : p2 + 8])[0]
                    p2 += 8
                else:
                    vr, p2 = decode_varint(raw, p2)
                    v = decode_scalar(ftype, 0, vr)
                row[fname].append(v)
        else:
            val = decode_scalar(ftype, wtype, raw)
            if label == "repeated":
                row[fname].append(val)
            else:
                row[fname] = val
    return row

def load_table_rows(table_name):
    path = os.path.join(TDIR, table_name.lower() + ".data")
    data = open(path, "rb").read()
    proto_txt, body, basetypes = unpack_publicmessage(data)
    msg_name, fields = parse_proto2_schema(proto_txt)
    rows = []
    pos = 0
    while pos < len(body):
        tag, pos = decode_varint(body, pos)
        assert (tag >> 3) == 1 and (tag & 7) == 2
        ln, pos = decode_varint(body, pos)
        row_buf = body[pos : pos + ln]
        pos += ln
        row = decode_row(row_buf, fields)
        if row:
            rows.append(row)
    return rows, fields, basetypes

ZIG_KEYWORDS = {"type", "error", "align", "allowzero", "and", "asm", "async", "await", "break", "catch", "comptime", "const", "continue", "defer", "else", "enum", "errdefer", "export", "extern", "fn", "for", "if", "inline", "noalias", "nosuspend", "opaque", "or", "orelse", "packed", "pub", "resume", "return", "linksection", "struct", "suspend", "switch", "test", "threadlocal", "try", "union", "unreachable", "usingnamespace", "var", "volatile", "while"}

def fmt_zon_ident(name):
    if name in ZIG_KEYWORDS:
        return f'.@"{name}"'
    return f".{name}"

def fmt_zon_str(s):
    out = ['"']
    for ch in s:
        code = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif code < 0x20:
            out.append(f"\\x{code:02x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)

def fmt_float(v):
    if v == int(v):
        return str(int(v))
    s = f"{v:.6g}"
    return s

def fmt_zon_val(val, ztype):
    if val is None:
        return "null"
    if ztype.startswith("?"):
        return fmt_zon_val(val, ztype[1:])
    if ztype == "bool":
        return "true" if val else "false"
    if ztype in ("u32", "u64", "i32", "i64"):
        return str(int(val))
    if ztype == "f32":
        return fmt_float(float(val))
    if ztype == "str":
        return fmt_zon_str(str(val))
    if ztype == "[]str":
        return ".{" + ", ".join(fmt_zon_str(str(x)) for x in val) + "}"
    if ztype in ("[]u32", "[]u64", "[]i32", "[]i64"):
        return ".{" + ", ".join(str(int(x)) for x in val) + "}"
    if ztype == "[3]i64":
        # StringList format: ['Vector3Int' or similar, x, y, z] or [x, y, z]
        nums = [x for x in val if re.match(r"^-?\d+(\.\d+)?$", str(x))]
        assert len(nums) == 3, f"Unexpected [3]i64 basetype list: {val}"
        return ".{" + ", ".join(str(int(round(float(x)))) for x in nums) + "}"
    if ztype == "[3]f32":
        nums = [x for x in val if re.match(r"^-?\d+(\.\d+)?$", str(x))]
        assert len(nums) == 3, f"Unexpected [3]f32 basetype list: {val}"
        return ".{" + ", ".join(fmt_float(float(x)) for x in nums) + "}"
    raise ValueError(f"Unknown ztype {ztype}")

# Exact schema mappings matching roze-src/src/assets/tables.zig:
# tuple: (zon_field_name, proto_field_name, ztype, default_val)
SCHEMAS = {
    "p_charactertable": [
        ("id", "ID", "u32", 0),
        ("identity_type", "Identity_Type", "i32", 0),
        ("element_type", "Element_Type", "i32", 0),
        ("rare_type", "Rare_Type", "i32", 0),
        ("develop_attribute_id", "Develop_Attribute_Id", "u32", 0),
        ("fixed_attribute_id", "Fixed_Attribute_Id", "u32", 0),
        ("break_up_template_id", "Break_Up_TemplateID", "u32", 0),
        ("awaken_item_id", "Awaken_Item_Id", "u32", 0),
        ("init_silver_creature", "Init_Silver_Creature", "?u32", None),
    ],
    "p_leveluptemplatetable": [
        ("id", "ID", "u32", 0),
        ("break_level", "BreakLevel", "u32", 0),
        ("level", "Level", "u32", 0),
        ("scale_maxhp", "Scale_MAXHP", "u32", 0),
        ("scale_atk", "Scale_ATK", "u32", 0),
        ("scale_def", "Scale_DEF", "u32", 0),
    ],
    "p_developattributetable": [
        ("id", "ID", "u32", 0),
        ("maxhp", "MAXHP", "i32", 0),
        ("atk", "ATK", "i32", 0),
        ("def", "DEF", "i32", 0),
        ("atk_critical_chance", "ATK_CriticalChance", "i32", 0),
        ("atk_critical_damage", "ATK_CriticalDamage", "i32", 0),
        ("def_critical_damage_res", "DEF_CriticalDamage_RES", "i32", 0),
        ("blood_absorption_efficiency", "BloodAbsorptionEfficiency", "i32", 0),
        ("atk_heal_add_rate", "ATK_Heal_Add_Rate", "i32", 0),
        ("def_heal_add_rate", "DEF_Heal_Add_Rate", "i32", 0),
        ("atk_ignore_target_defence", "ATK_IgnoreTargetDefence", "i32", 0),
        ("atk_slash_spec", "ATK_Slash_Spec", "i32", 0),
        ("atk_strike_spec", "ATK_Strike_Spec", "i32", 0),
        ("atk_pierce_spec", "ATK_Pierce_Spec", "i32", 0),
        ("atk_fire_spec", "ATK_Fire_Spec", "i32", 0),
        ("atk_ice_spec", "ATK_Ice_Spec", "i32", 0),
        ("atk_thunder_spec", "ATK_Thunder_Spec", "i32", 0),
        ("atk_gravity_spec", "ATK_Gravity_Spec", "i32", 0),
        ("atk_radiation_spec", "ATK_Radiation_Spec", "i32", 0),
        ("atk_burst_spec", "ATK_Burst_Spec", "i32", 0),
        ("atk_body_part_break_add_rate", "ATK_BodyPartBreak_Add_Rate", "i32", 0),
        ("atk_pursue_break_def", "ATK_Pursue_BreakDEF", "i32", 0),
        ("atk_pursue_catalyst", "ATK_Pursue_Catalyst", "i32", 0),
        ("atk_abn_elem_master", "ATK_AbnElem_Master", "i32", 0),
        ("atk_fire_damage_add_rate", "ATK_FireDamage_Add_Rate", "i32", 0),
        ("atk_ice_damage_add_rate", "ATK_IceDamage_Add_Rate", "i32", 0),
        ("atk_thunder_damage_add_rate", "ATK_ThunderDamage_Add_Rate", "i32", 0),
        ("atk_gravity_damage_add_rate", "ATK_GravityDamage_Add_Rate", "i32", 0),
        ("atk_radiation_damage_add_rate", "ATK_RadiationDamage_Add_Rate", "i32", 0),
        ("atk_silver_damage_add_rate", "ATK_SilverDamage_Add_Rate", "i32", 0),
        ("atk_black_iron_damage_add_rate", "ATK_BlackIronDamage_Add_Rate", "i32", 0),
        ("liquid_absorb_rate", "Liquid_AbsorbRate", "i32", 0),
        ("atk_abn_elem_accum_efficiency", "ATK_AbnElemAccumEfficiency", "i32", 0),
        ("atk_non_break_damage", "ATK_NonBreakDamage", "i32", 0),
        ("atk_abn_critical_chance", "ATK_Abn_CriticalChance", "i32", 0),
        ("atk_abn_critical_damage", "ATK_Abn_CriticalDamage", "i32", 0),
        ("horse_stamina_cost_modifier", "HorseStaminaCostModifier", "i32", 0),
    ],
    "c_battleattributetable": [
        ("id", "ID", "u32", 0),
        ("attr_enum", "Attr_Enum", "i32", 0),
        ("allow_character_only", "Allow_CharacterOnly", "bool", False),
        ("allow_monster_only", "Allow_MonsterOnly", "bool", False),
        ("allow_permyriad", "Allow_Permyriad", "bool", False),
        ("maximum", "Maximum", "i32", 0),
        ("minimum", "Minimum", "i32", 0),
        ("default", "Default", "i32", 0),
    ],
    "c_guidetable": [
        ("id", "ID", "u32", 0),
        ("sub_id", "SubID", "u32", 0),
        ("order", "Order", "u32", 0),
    ],
    "p_guideplatformtable": [
        ("id", "ID", "u32", 0),
        ("guide_active_sequence", "GuideActiveSequence", "?u32", None),
        ("guide_id_pc", "GuideID_PC", "u32", 0),
        ("guide_id_mobile", "GuideID_Mobile", "?u32", None),
        ("guide_id_gamepad", "GuideID_Gamepad", "?u32", None),
        ("is_passively", "IsPassively", "u32", 0),
        ("is_save_local", "IsSaveLocal", "u32", 0),
        ("is_key_guide", "IsKeyGuide", "?u32", None),
        ("enable_system_function_type", "EnableSystemFunctionType", "?u32", None),
        ("dependent_group", "DependentGroup", "[]str", []),
        ("delay_time", "DelayTime", "f32", 0.0),
        ("guide_unlock_type", "GuideUnlockType", "i32", 0),
        ("event_type1", "EventType1", "?i32", None),
        ("event_args1", "EventArgs1", "?str", None),
        ("event_type2", "EventType2", "?i32", None),
        ("event_args2", "EventArgs2", "?str", None),
        ("event_type3", "EventType3", "?i32", None),
        ("event_args3", "EventArgs3", "?str", None),
    ],
    "p_regiontable": [
        ("id", "ID", "u32", 0),
        ("region_name", "RegionName", "u64", 0),
        ("region_icon", "RegionIcon", "str", ""),
        ("sub_region_id", "SubRegionID", "[]u64", []),
    ],
    "c_subregionconfigreadtarget": [
        ("id", "ID", "u64", 0),
        ("region_progress_sheet", "RegionProgressSheet", "str", ""),
        ("region_sequence_sheet", "RegionSequenceSheet", "str", ""),
        ("sequence_ui_sheet", "SequenceUISheet", "str", ""),
    ],
    "p_functionalnpctable": [
        ("id", "ID", "u64", 0),
        ("map_id", "MapID", "u64", 0),
        ("position", "Position", "[3]i64", [0, 0, 0]),
        ("rotation", "Rotation", "[3]f32", [0.0, 0.0, 0.0]),
        ("type", "Type", "i32", 0),
        ("template_id", "TemplateID", "u64", 0),
        ("npc_info_id", "NPCInfoID", "u32", 0),
        ("extra_info", "ExtraInfo", "?str", None),
        ("poi_task_id", "POITaskID", "u64", 0),
    ],
}

REGION_PROGRESS_SCHEMA = [
    ("id", "ID", "u64", 0),
    ("sequence_id", "SequenceID", "[]u32", []),
]

REGION_SEQUENCE_SCHEMA = [
    ("id", "ID", "u32", 0),
    ("sub_region_name", "SubRegionName", "str", ""),
    ("type", "Type", "u32", 0),
    ("param_id", "ParamID", "[]u64", []),
    ("param_num", "ParamNum", "u32", 0),
    ("icon", "Icon", "str", ""),
]

def export_table(tname, schema):
    rows, fields, btypes = load_table_rows(tname)
    # Sort deterministically by ID
    rows.sort(key=lambda r: r.get("ID", 0))
    lines = [".{"]
    for r in rows:
        lines.append("    .{")
        for zname, pname, ztype, default in schema:
            val = r.get(pname, default)
            # Note: in proto2, empty optional string or 0 optional field might be absent or present
            if ztype.startswith("?") and pname not in r:
                val = None
            elif ztype == "?str" and val == "":
                val = None
            lines.append(f"        {fmt_zon_ident(zname)} = {fmt_zon_val(val, ztype)},")
        lines.append("    },")
    lines.append("}\n")
    out_path = os.path.join(OUT_DIR, tname + ".zon")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"Exported {tname}.zon: {len(rows)} rows ({os.path.getsize(out_path)} bytes)")
    return rows

def main():
    sub_rows = export_table("c_subregionconfigreadtarget", SCHEMAS["c_subregionconfigreadtarget"])
    p_sheets = sorted({r["RegionProgressSheet"] for r in sub_rows if r.get("RegionProgressSheet")})
    s_sheets = sorted({r["RegionSequenceSheet"] for r in sub_rows if r.get("RegionSequenceSheet")})
    print("Referenced RegionProgressSheets:", p_sheets)
    print("Referenced RegionSequenceSheets:", s_sheets)

    for tname, schema in SCHEMAS.items():
        if tname == "c_subregionconfigreadtarget":
            continue
        rows = export_table(tname, schema)
        if tname == "p_charactertable":
            ids = [r["ID"] for r in rows]
            print("  Character IDs:", ids, "has 1504=", 1504 in ids)
        elif tname == "p_functionalnpctable":
            sp = [r for r in rows if r.get("ID") == 12020019]
            map_sps = [r for r in rows if r.get("MapID") == 100001001002 and r.get("Type") == 101]
            print("  SavePoint 12020019:", sp)
            print(f"  Map 100001001002 save points (type==101): count={len(map_sps)}, IDs={[r['ID'] for r in map_sps[:10]]}")

    for ps in p_sheets:
        export_table(ps.lower(), REGION_PROGRESS_SCHEMA)
    for ss in s_sheets:
        export_table(ss.lower(), REGION_SEQUENCE_SCHEMA)

    # Also check p_mapdatatable for map 100001001002 & 101001001001!
    mrows, _, _ = load_table_rows("p_mapdatatable")
    for mid in (100001001002, 101001001001):
        found = [r for r in mrows if r.get("ID") == mid]
        print(f"  P_MapDataTable[{mid}]:", found)

if __name__ == "__main__":
    main()
