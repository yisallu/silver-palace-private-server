#!/usr/bin/env python3
"""
Silver Palace 1.0.1.6 -> Roze .zon Asset Table Converter & Validator
Strictly matches the 10 Zig struct schemas in D:\SilverPalace\roze-src\src\assets\tables.zig:
  1. p_charactertable.zon               ([]const P_Character)
  2. p_leveluptemplatetable.zon         ([]const P_LevelUpTemplate)
  3. p_developattributetable.zon        ([]const P_DevelopAttribute)
  4. c_battleattributetable.zon         ([]const C_BattleAttribute)
  5. c_guidetable.zon                   ([]const C_Guide)
  6. p_guideplatformtable.zon           ([]const P_GuidePlatform)
  7. p_regiontable.zon                  ([]const P_Region)
  8. c_subregionconfigreadtarget.zon    ([]const C_SubRegionConfigReadTarget)
  9. p_functionalnpctable.zon           ([]const P_FunctionalNpc)
  10. p_regionprogresstable_*.zon       ([]const P_RegionProgress)
  11. p_regionsequencetable_*.zon       ([]const P_RegionSequence)
"""
import os
import re
import sys
import json
import math
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

ZIG_KEYWORDS = {
    "addrspace", "align", "allowzero", "and", "anyframe", "anytype", "asm", "async",
    "await", "break", "callconv", "catch", "comptime", "const", "continue", "defer",
    "else", "enum", "errdefer", "error", "export", "extern", "fn", "for", "if",
    "inline", "noalias", "noinline", "nosuspend", "opaque", "or", "orelse", "packed",
    "pub", "resume", "return", "linksection", "struct", "suspend", "switch", "test",
    "threadlocal", "try", "type", "union", "unreachable", "usingnamespace", "var",
    "volatile", "while",
}


def fmt_field_name(name: str) -> str:
    if name in ZIG_KEYWORDS:
        return f'.@"{name}"'
    return f".{name}"


def zig_escape_str(s: str) -> str:
    out = []
    for ch in s:
        c = ord(ch)
        if ch == '"':
            out.append('\\"')
        elif ch == '\\':
            out.append('\\\\')
        elif ch == '\n':
            out.append('\\n')
        elif ch == '\r':
            out.append('\\r')
        elif ch == '\t':
            out.append('\\t')
        elif c < 32 or c == 127:
            out.append(f"\\x{c:02x}")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def norm_key(k: str) -> str:
    """Normalize CamelCase / PascalCase / snake_case key to lowercase alphanumeric for fuzzy matching."""
    return re.sub(r"[^a-z0-9]", "", k.lower())


def build_key_lookup(row: Dict[str, Any]) -> Dict[str, Any]:
    lut = {}
    for k, v in row.items():
        lut[k] = v
        lut[k.lower()] = v
        lut[norm_key(k)] = v
    return lut


def get_val(lut: Dict[str, Any], field_name: str, aliases: List[str] = None) -> Any:
    candidates = [field_name] + (aliases or [])
    for c in candidates:
        if c in lut:
            return lut[c]
        if c.lower() in lut:
            return lut[c.lower()]
        nk = norm_key(c)
        if nk in lut:
            return lut[nk]
    return None


def coerce_val(val: Any, ftype: str) -> Any:
    if ftype.startswith("?"):
        inner = ftype[1:]
        if val is None or val == "" or (isinstance(val, dict) and len(val) == 0):
            return None
        # Note: in Lua tables, optional IDs / enums often use 0 or "" for null
        if inner in ("u32", "u64") and (val == 0 or val == "0"):
            return None
        return coerce_val(val, inner)

    if ftype in ("u32", "u64", "i32", "i64"):
        if val is None or val == "":
            return 0
        if isinstance(val, bool):
            return 1 if val else 0
        if isinstance(val, float):
            return int(round(val))
        if isinstance(val, str):
            return int(float(val))
        return int(val)

    if ftype == "f32":
        if val is None or val == "":
            return 0.0
        return float(val)

    if ftype == "bool":
        if isinstance(val, bool):
            return val
        if isinstance(val, (int, float)):
            return val != 0
        if isinstance(val, str):
            return val.strip().lower() in ("true", "1", "yes")
        return False

    if ftype == "str":
        if val is None:
            return ""
        if isinstance(val, float) and val.is_integer():
            return f"{int(val)}.0"
        return str(val)

    if ftype.startswith("slice:"):
        elem_t = ftype.split(":", 1)[1]
        if val is None or val == "":
            return []
        if isinstance(val, dict):
            # Lua array table {"1": x, "2": y}
            items = sorted(((int(k), v) for k, v in val.items() if str(k).isdigit()), key=lambda x: x[0])
            return [coerce_val(v, elem_t) for _, v in items]
        if isinstance(val, list):
            return [coerce_val(v, elem_t) for v in val]
        if isinstance(val, str):
            parts = [p.strip() for p in re.split(r"[,;|]", val) if p.strip()]
            return [coerce_val(p, elem_t) for p in parts]
        return [coerce_val(val, elem_t)]

    if ftype == "vec3:i64":
        arr = coerce_val(val, "slice:i64")
        if isinstance(val, dict) and not arr:
            arr = [
                coerce_val(val.get("X", val.get("x", 0)), "i64"),
                coerce_val(val.get("Y", val.get("y", 0)), "i64"),
                coerce_val(val.get("Z", val.get("z", 0)), "i64"),
            ]
        while len(arr) < 3:
            arr.append(0)
        return arr[:3]

    if ftype == "vec3:f32":
        arr = coerce_val(val, "slice:f32")
        if isinstance(val, dict) and not arr:
            arr = [
                coerce_val(val.get("Pitch", val.get("X", val.get("x", 0.0))), "f32"),
                coerce_val(val.get("Yaw", val.get("Y", val.get("y", 0.0))), "f32"),
                coerce_val(val.get("Roll", val.get("Z", val.get("z", 0.0))), "f32"),
            ]
        while len(arr) < 3:
            arr.append(0.0)
        return arr[:3]

    raise ValueError(f"Unknown type spec: {ftype}")


def format_zon_value(val: Any, ftype: str) -> str:
    if ftype.startswith("?"):
        if val is None:
            return "null"
        return format_zon_value(val, ftype[1:])
    if ftype in ("u32", "u64", "i32", "i64"):
        return str(int(val))
    if ftype == "f32":
        if float(val).is_integer():
            return str(int(val))
        return f"{float(val):.6g}"
    if ftype == "bool":
        return "true" if val else "false"
    if ftype == "str":
        return zig_escape_str(str(val))
    if ftype.startswith("slice:"):
        inner = ftype.split(":", 1)[1]
        inner_str = ", ".join(format_zon_value(x, inner) for x in val)
        return ".{" + inner_str + "}"
    if ftype == "vec3:i64":
        return ".{" + ", ".join(str(int(x)) for x in val) + "}"
    if ftype == "vec3:f32":
        return ".{" + ", ".join(format_zon_value(x, "f32") for x in val) + "}"
    raise ValueError(f"Cannot format {ftype}")


SCHEMAS = {
    "P_Character": [
        ("id", "u32", ["CharacterId", "RoleId"]),
        ("identity_type", "i32", []),
        ("element_type", "i32", []),
        ("rare_type", "i32", []),
        ("develop_attribute_id", "u32", []),
        ("fixed_attribute_id", "u32", []),
        ("break_up_template_id", "u32", ["BreakupTemplateId"]),
        ("awaken_item_id", "u32", []),
        ("init_silver_creature", "?u32", []),
    ],
    "P_LevelUpTemplate": [
        ("id", "u32", []),
        ("break_level", "u32", []),
        ("level", "u32", []),
        ("scale_maxhp", "u32", ["ScaleMaxHP"]),
        ("scale_atk", "u32", []),
        ("scale_def", "u32", []),
    ],
    "P_DevelopAttribute": [
        ("id", "u32", []),
        ("maxhp", "i32", ["MaxHP"]),
        ("atk", "i32", []),
        ("def", "i32", []),
        ("atk_critical_chance", "i32", []),
        ("atk_critical_damage", "i32", []),
        ("def_critical_damage_res", "i32", []),
        ("blood_absorption_efficiency", "i32", []),
        ("atk_heal_add_rate", "i32", []),
        ("def_heal_add_rate", "i32", []),
        ("atk_ignore_target_defence", "i32", ["AtkIgnoreTargetDefense"]),
        ("atk_slash_spec", "i32", []),
        ("atk_strike_spec", "i32", []),
        ("atk_pierce_spec", "i32", []),
        ("atk_fire_spec", "i32", []),
        ("atk_ice_spec", "i32", []),
        ("atk_thunder_spec", "i32", []),
        ("atk_gravity_spec", "i32", []),
        ("atk_radiation_spec", "i32", []),
        ("atk_burst_spec", "i32", []),
        ("atk_body_part_break_add_rate", "i32", []),
        ("atk_pursue_break_def", "i32", []),
        ("atk_pursue_catalyst", "i32", []),
        ("atk_abn_elem_master", "i32", []),
        ("atk_fire_damage_add_rate", "i32", []),
        ("atk_ice_damage_add_rate", "i32", []),
        ("atk_thunder_damage_add_rate", "i32", []),
        ("atk_gravity_damage_add_rate", "i32", []),
        ("atk_radiation_damage_add_rate", "i32", []),
        ("atk_silver_damage_add_rate", "i32", []),
        ("atk_black_iron_damage_add_rate", "i32", []),
        ("liquid_absorb_rate", "i32", []),
        ("atk_abn_elem_accum_efficiency", "i32", []),
        ("atk_non_break_damage", "i32", []),
        ("atk_abn_critical_chance", "i32", []),
        ("atk_abn_critical_damage", "i32", []),
        ("horse_stamina_cost_modifier", "i32", []),
    ],
    "C_BattleAttribute": [
        ("id", "u32", []),
        ("attr_enum", "i32", []),
        ("allow_character_only", "bool", []),
        ("allow_monster_only", "bool", []),
        ("allow_permyriad", "bool", []),
        ("maximum", "i32", []),
        ("minimum", "i32", []),
        ("default", "i32", []),
    ],
    "C_Guide": [
        ("id", "u32", []),
        ("sub_id", "u32", []),
        ("order", "u32", []),
    ],
    "P_GuidePlatform": [
        ("id", "u32", []),
        ("guide_active_sequence", "?u32", []),
        ("guide_id_pc", "u32", ["GuideIdPC"]),
        ("guide_id_mobile", "?u32", []),
        ("guide_id_gamepad", "?u32", []),
        ("is_passively", "u32", []),
        ("is_save_local", "u32", []),
        ("is_key_guide", "?u32", []),
        ("enable_system_function_type", "?u32", []),
        ("dependent_group", "slice:str", []),
        ("delay_time", "f32", []),
        ("guide_unlock_type", "i32", []),
        ("event_type1", "?i32", []),
        ("event_args1", "?str", []),
        ("event_type2", "?i32", []),
        ("event_args2", "?str", []),
        ("event_type3", "?i32", []),
        ("event_args3", "?str", []),
    ],
    "P_Region": [
        ("id", "u32", []),
        ("region_name", "u64", []),
        ("region_icon", "str", []),
        ("sub_region_id", "slice:u64", []),
    ],
    "C_SubRegionConfigReadTarget": [
        ("id", "u64", ["SubRegionId"]),
        ("region_progress_sheet", "str", ["PRegionProgressTable", "RegionProgressTable"]),
        ("region_sequence_sheet", "str", ["PRegionSequenceTable", "RegionSequenceTable"]),
        ("sequence_ui_sheet", "str", ["CRegionSequenceUITable", "RegionSequenceUITable"]),
    ],
    "P_RegionProgress": [
        ("id", "u64", ["SubRegionId"]),
        ("sequence_id", "slice:u32", []),
    ],
    "P_RegionSequence": [
        ("id", "u32", ["SequenceId"]),
        ("sub_region_name", "str", []),
        ("type", "u32", []),
        ("param_id", "slice:u64", ["Param1", "ParamId"]),
        ("param_num", "u32", ["Param2", "ParamNum"]),
        ("icon", "str", []),
    ],
    "P_FunctionalNpc": [
        ("id", "u64", []),
        ("map_id", "u64", []),
        ("position", "vec3:i64", ["Pos"]),
        ("rotation", "vec3:f32", ["Rot"]),
        ("type", "i32", []),
        ("template_id", "u64", []),
        ("npc_info_id", "u32", ["NPCInfoId"]),
        ("extra_info", "?str", []),
        ("poi_task_id", "u64", ["POITaskId"]),
    ],
}


def rows_to_zon(rows: List[Dict[str, Any]], schema_name: str, compact: bool = False) -> str:
    schema = SCHEMAS[schema_name]
    # Sort rows by numeric id if available
    def sort_key(r):
        lut = build_key_lookup(r)
        v = get_val(lut, schema[0][0], schema[0][2])
        try:
            return int(v)
        except Exception:
            return 0

    sorted_rows = sorted(rows, key=sort_key)
    lines = [".{"]
    for r in sorted_rows:
        lut = build_key_lookup(r)
        if compact:
            parts = []
            for fname, ftype, aliases in schema:
                raw_v = get_val(lut, fname, aliases)
                cv = coerce_val(raw_v, ftype)
                parts.append(f"{fmt_field_name(fname)} = {format_zon_value(cv, ftype)}")
            lines.append("    .{ " + ", ".join(parts) + " },")
        else:
            lines.append("    .{")
            for fname, ftype, aliases in schema:
                raw_v = get_val(lut, fname, aliases)
                cv = coerce_val(raw_v, ftype)
                lines.append(f"        {fmt_field_name(fname)} = {format_zon_value(cv, ftype)},")
            lines.append("    },")
    lines.append("}\n")
    return "\n".join(lines)


if __name__ == "__main__":
    print("export_zon.py framework loaded successfully. Schemas:", list(SCHEMAS.keys()))
