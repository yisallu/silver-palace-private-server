-- Universal Lua 5.4 Table to JSON dumper
-- Usage: lua54.exe dump_lua_table.lua <input.luac_or_lua> <output.json>
local in_path = arg[1]
local out_path = arg[2]
assert(in_path and out_path, "Usage: lua54 dump_lua_table.lua <in> <out>")

-- Provide safe dummy globals/metatables often referenced by game config tables (e.g. ReadOnly wrappers, Vector3, etc.)
setmetatable(_G, {
  __index = function(t, k)
    if k == "ReadOnly" or k == "SetReadOnly" or k == "protect" or k == "FreezeTable" then
      return function(tbl) return tbl end
    end
    return nil
  end
})

local function escape_json_str(s)
  s = tostring(s)
  s = s:gsub('\\', '\\\\')
       :gsub('"', '\\"')
       :gsub('\b', '\\b')
       :gsub('\f', '\\f')
       :gsub('\n', '\\n')
       :gsub('\r', '\\r')
       :gsub('\t', '\\t')
  return '"' .. s .. '"'
end

local function is_array(tbl)
  local count = 0
  local max_k = 0
  for k, _ in pairs(tbl) do
    if type(k) ~= "number" or k < 1 or math.floor(k) ~= k then
      return false, 0
    end
    if k > max_k then max_k = k end
    count = count + 1
  end
  if count == 0 then return true, 0 end
  -- Treat dense 1..N as JSON array; sparse numeric keys (like row IDs 101, 102, 1504) as JSON object!
  if max_k == count then
    return true, count
  end
  return false, 0
end

local function to_json(val, visited)
  visited = visited or {}
  local tv = type(val)
  if tv == "nil" then
    return "null"
  elseif tv == "boolean" then
    return val and "true" or "false"
  elseif tv == "number" then
    if val ~= val or val == math.huge or val == -math.huge then
      return "0"
    end
    if math.type(val) == "integer" then
      return string.format("%d", val)
    else
      return string.format("%.10g", val)
    end
  elseif tv == "string" then
    return escape_json_str(val)
  elseif tv == "table" then
    if visited[val] then return "null" end
    visited[val] = true
    local arr, n = is_array(val)
    local parts = {}
    if arr then
      for i = 1, n do
        parts[#parts + 1] = to_json(val[i], visited)
      end
      visited[val] = nil
      return "[" .. table.concat(parts, ",") .. "]"
    else
      for k, v in pairs(val) do
        local kt = type(k)
        if kt == "string" or kt == "number" then
          local vt = type(v)
          if vt ~= "function" and vt ~= "userdata" and vt ~= "thread" then
            parts[#parts + 1] = escape_json_str(tostring(k)) .. ":" .. to_json(v, visited)
          end
        end
      end
      visited[val] = nil
      return "{" .. table.concat(parts, ",") .. "}"
    end
  else
    return "null"
  end
end

local chunk, err = loadfile(in_path)
if not chunk then
  io.stderr:write("loadfile failed: " .. tostring(err) .. "\n")
  os.exit(1)
end

local ok, res = pcall(chunk)
if not ok then
  io.stderr:write("pcall failed: " .. tostring(res) .. "\n")
  os.exit(2)
end

-- If script populated a global table instead of returning directly, check newly created globals
if type(res) ~= "table" then
  for k, v in pairs(_G) do
    if type(v) == "table" and (k:match("^[PC]_") or k:match("Table$")) then
      res = v
      break
    end
  end
end

local f = assert(io.open(out_path, "wb"))
f:write(to_json(res))
f:close()
