-- JS 代码视图隐藏块（官方有 JSON/XML/domain 定义，但不在积木盒）：
--   atob / btoa / parseInt / parseFloat / isNaN / isFinite / setTimeout / clearTimeout /
--   setInterval / clearInterval，以及复合赋值 math_add_assign…、math_increment/decrement。
-- 官方实现（编辑器 bundle domain 表）：
--   atob: function(e){ try { return window.atob(e.encoded) } catch { return "" } }
--   btoa: function(e){ try { return window.btoa(e.data) } catch { return "" } }
--   parseInt: Number.parseInt(str, radix)，NaN 保持 NaN；parseFloat 同理
--   isNaN: Number.isNaN(value)；isFinite: Number.isFinite(value)
--   math_add_assign: e.set(r, VAR, Number(e.get(r,VAR)||0) + Number(value))
local V = require("rt.values")

local M = {}

local B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
local B64_INDEX = {}
for i = 1, #B64 do B64_INDEX[B64:sub(i, i)] = i - 1 end

local function b64_decode(s)
  s = tostring(s or ""):gsub("[^A-Za-z0-9+/=]", "")
  local out = {}
  local acc, bits = 0, 0
  for i = 1, #s do
    local ch = s:sub(i, i)
    if ch == "=" then break end
    local v = B64_INDEX[ch]
    if v == nil then return nil end
    acc = acc * 64 + v
    bits = bits + 6
    if bits >= 8 then
      bits = bits - 8
      local byte = math.floor(acc / 2 ^ bits) % 256
      acc = acc % 2 ^ bits
      out[#out + 1] = string.char(byte)
    end
  end
  return table.concat(out)
end

local function b64_encode(s)
  s = tostring(s or "")
  local out = {}
  local i = 1
  while i <= #s do
    local a = s:byte(i) or 0
    local b = s:byte(i + 1)
    local c = s:byte(i + 2)
    local n = a * 65536 + (b or 0) * 256 + (c or 0)
    local c1 = math.floor(n / 262144) % 64
    local c2 = math.floor(n / 4096) % 64
    local c3 = math.floor(n / 64) % 64
    local c4 = n % 64
    out[#out + 1] = B64:sub(c1 + 1, c1 + 1) .. B64:sub(c2 + 1, c2 + 1)
      .. (b and B64:sub(c3 + 1, c3 + 1) or "=") .. (c and B64:sub(c4 + 1, c4 + 1) or "=")
    i = i + 3
  end
  return table.concat(out)
end

local function js_truthy_num(v)
  -- 官方 `e.get(r,s)||0` 的 JS 真值：undefined/0/""/false/NaN → 0，其余原值交给 Number()
  if v == nil or v == false or v == 0 or v == "" then return 0 end
  if type(v) == "number" and v ~= v then return 0 end
  return v
end

function M.atob(self, args)
  local s = b64_decode(args.encoded)
  if not s then return "" end
  return s
end

function M.btoa(self, args)
  return b64_encode(args.data)
end

function M.parseInt(self, args)
  local s = tostring(args.str or "")
  local radix = tonumber(args.radix) or 10
  s = s:gsub("^%s+", ""):gsub("%s+$", "")
  local sign = 1
  if s:sub(1, 1) == "-" then sign = -1; s = s:sub(2)
  elseif s:sub(1, 1) == "+" then s = s:sub(2) end
  if radix == 16 or radix == 0 then
    if s:sub(1, 2):lower() == "0x" then s = s:sub(3); radix = 16 end
  end
  if radix == 0 then radix = 10 end
  if radix < 2 or radix > 36 then return 0 / 0 end
  local digits = "0123456789abcdefghijklmnopqrstuvwxyz"
  local n, any = 0, false
  for i = 1, #s do
    local d = digits:find(s:sub(i, i):lower(), 1, true)
    if not d or d - 1 >= radix then break end
    n = n * radix + (d - 1)
    any = true
  end
  if not any then return 0 / 0 end
  return sign * n
end

function M.parseFloat(self, args)
  local s = tostring(args.str or "")
  s = s:gsub("^%s+", ""):gsub("%s+$", "")
  local num = s:match("^[+-]?%d*%.?%d+[eE][+-]?%d+") or s:match("^[+-]?%d*%.?%d+") or s:match("^[+-]?%d+")
  if not num then return 0 / 0 end
  return tonumber(num) or (0 / 0)
end

function M.isNaN(self, args)
  local v = args.value
  if type(v) ~= "number" then v = V.js_num(v) end
  return v ~= v
end

function M.isFinite(self, args)
  local v = args.value
  if type(v) ~= "number" then v = V.js_num(v) end
  if v ~= v then return false end
  return v ~= math.huge and v ~= -math.huge
end

-- 定时器：官方用 window.setTimeout/setInterval（回调是 JS 闭包）。本运行时是 Lua 线程
-- 模型，无法执行 JS 回调；返回 0（官方在 try/catch 失败时同样返回 0），clear 为空操作。
function M.setTimeout(self, args) return 0 end
function M.setInterval(self, args) return 0 end
function M.clearTimeout(self, args) return nil end
function M.clearInterval(self, args) return nil end

-- 复合赋值：VAR 为代码视图变量名（线程级脚本变量）
local function var_get(th, name)
  return th and th.script_vars and th.script_vars[name]
end

local function var_set(th, name, v)
  if th and th.script_vars then th.script_vars[name] = v end
end

local function assign(self, args, th, op)
  local name = tostring(args.VAR or "")
  local cur = V.js_num(js_truthy_num(var_get(th, name)))
  local val = V.js_num(args.value)
  local out
  if op == "+" then out = cur + val
  elseif op == "-" then out = cur - val
  elseif op == "*" then out = cur * val
  elseif op == "/" then out = cur / val
  elseif op == "%" then out = cur % val
  end
  var_set(th, name, out)
  return nil
end

function M.math_add_assign(self, args, th) return assign(self, args, th, "+") end
function M.math_sub_assign(self, args, th) return assign(self, args, th, "-") end
function M.math_mul_assign(self, args, th) return assign(self, args, th, "*") end
function M.math_div_assign(self, args, th) return assign(self, args, th, "/") end
function M.math_mod_assign(self, args, th) return assign(self, args, th, "%") end

function M.math_increment(self, args, th)
  local name = tostring(args.VAR or "")
  local cur = V.js_num(js_truthy_num(var_get(th, name)))
  var_set(th, name, cur + 1)
  return nil
end

function M.math_decrement(self, args, th)
  local name = tostring(args.VAR or "")
  local cur = V.js_num(js_truthy_num(var_get(th, name)))
  var_set(th, name, cur - 1)
  return nil
end

return M
