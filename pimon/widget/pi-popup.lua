-- Optional Hammerspoon view: run the pimon daemon separately.
local M = {}

local HOTKEY_MODS = { "alt" }
local HOTKEY_KEY  = "p"

local STALE_AFTER = 30   -- seconds without an update before we call it stale
local REFRESH     = 2    -- seconds between redraws while the popup is open
local SPARK_LEN   = 40   -- sparkline length

local WIDTH       = 520
local LINE_H      = 18
local PAD         = 16
local FONT        = "Menlo"
local TEXT_SIZE   = 12
local HEAD_SIZE   = 15
local TITLE_H     = 34

local HOME         = os.getenv("HOME") or ""
local STATE_DIR    = os.getenv("XDG_STATE_HOME") or (HOME .. "/.local/state")
local STATUS_FILE  = os.getenv("PIMON_STATUS_FILE") or (STATE_DIR .. "/pimon/status.json")
local HISTORY_FILE = STATE_DIR .. "/pimon/history.jsonl"

-- Status colours. Every row also spells out its label and value, so the popup
-- stays readable without relying on colour alone.
local COLOR = {
  ok      = { red = 0.36, green = 0.80, blue = 0.53, alpha = 1 },
  warn    = { red = 0.97, green = 0.76, blue = 0.29, alpha = 1 },
  crit    = { red = 0.95, green = 0.42, blue = 0.42, alpha = 1 },
  unknown = { red = 0.58, green = 0.58, blue = 0.64, alpha = 1 },
  stale   = { red = 0.58, green = 0.58, blue = 0.64, alpha = 1 },
  label   = { red = 0.76, green = 0.76, blue = 0.81, alpha = 1 },
  text    = { red = 0.92, green = 0.92, blue = 0.95, alpha = 1 },
  dim     = { red = 0.48, green = 0.48, blue = 0.54, alpha = 1 },
  head    = { red = 0.52, green = 0.60, blue = 0.71, alpha = 1 },
}
local BG     = { red = 0.09, green = 0.09, blue = 0.11, alpha = 0.97 }
local BORDER = { red = 0.22, green = 0.22, blue = 0.26, alpha = 1 }

local state = { data = nil, err = nil, at = nil, stale = false }
local layers = nil   -- array of hs.drawing objects, in paint order
local win = nil       -- non-nil while the popup is open

-- ---------------------------------------------------------------- helpers
local function readFile(path)
  local f = io.open(path, "r")
  if not f then return nil end
  local body = f:read("*a")
  f:close()
  return body
end

local BLOCKS = { "▁", "▂", "▃", "▄", "▅", "▆", "▇", "█" }

--- Render numeric values as a unicode sparkline scaled to their own range.
local function sparkline(values, width)
  local vals = {}
  for _, v in ipairs(values or {}) do
    if type(v) == "number" then vals[#vals + 1] = v end
  end
  if #vals < 2 then return string.rep("·", math.max(2, #vals)) end
  if #vals > width then
    local trimmed = {}
    for i = #vals - width + 1, #vals do trimmed[#trimmed + 1] = vals[i] end
    vals = trimmed
  end
  local lo, hi = vals[1], vals[1]
  for _, v in ipairs(vals) do
    if v < lo then lo = v end
    if v > hi then hi = v end
  end
  -- A flat series must not divide by zero. Note (hi - lo) or 1 does NOT work
  -- here: in Lua 0 is truthy, so that would keep 0 and produce NaN indices.
  local span = hi - lo
  if span == 0 then span = 1 end
  local out = {}
  for i, v in ipairs(vals) do
    out[i] = BLOCKS[math.floor(((v - lo) / span) * (#BLOCKS - 1) + 0.5) + 1]
  end
  return table.concat(out)
end

--- Pull one numeric field out of the JSON-lines history file.
local function series(key, limit)
  local body = readFile(HISTORY_FILE)
  if not body then return {} end
  local vals = {}
  for line in body:gmatch("[^\n]+") do
    local n = tonumber(line:match('"' .. key .. '":(%-?[%d%.eE]+)'))
    if n then vals[#vals + 1] = n end
  end
  if #vals > limit then
    local trimmed = {}
    for i = #vals - limit + 1, #vals do trimmed[#trimmed + 1] = vals[i] end
    return trimmed
  end
  return vals
end

local function uptime(sec)
  if type(sec) ~= "number" then return "--" end
  return string.format("%dd %dh", math.floor(sec / 86400), math.floor((sec % 86400) / 3600))
end

--- The verdict to present. A stale reading is never shown as healthy, even
--- when the last thing it said was fine: we cannot vouch for the present.
local function currentStatus()
  if state.stale then return "stale" end
  local s = state.data and state.data.summary
  if not s then return (state.err and "crit") or "unknown" end
  return s.worst
end

local function headline()
  local map = {
    ok = "Pi healthy", warn = "Pi needs attention",
    crit = "Pi CRITICAL", unknown = "Pi: no data", stale = "Pi: data is stale",
  }
  return map[currentStatus()] or map.unknown
end

-- The same grouping the CLI uses, so the two surfaces read identically.
local SECTIONS = {
  { "POWER & THERMAL", function(k) return k == "throttle" or k == "temp" or k == "volts" end },
  { "CPU & MEMORY",    function(k) return k == "load" or k == "mem" or k == "swap" end },
  { "STORAGE",         function(k) return k:sub(1, 5) == "disk:" end },
  { "SERVICES",        function(k) return k == "units" or k == "docker" end },
  { "NETWORK",         function(k) return k == "net" end },
}

-- ---------------------------------------------------------------- rendering
--- Build the list of text lines the popup shows. Returned as data (not drawn)
--- so the contract test can assert on exactly what a user would see.
function M.lines()
  local out = {}
  local function add(text, color, size)
    out[#out + 1] = { text = text, color = color, size = size }
  end

  local d = state.data
  local s = d and d.summary
  local st = currentStatus()

  add(headline(), COLOR[st] or COLOR.unknown, HEAD_SIZE)
  if s then
    add(string.format("%s  ·  %s  ·  up %s",
      tostring(d.host or "?"),
      tostring((d.net and d.net.tailscale) or d.ip or "?"),
      uptime(s.uptimeSec)), COLOR.dim, TEXT_SIZE)
  end

  -- The fault banner is deliberately independent of whether we still hold a
  -- reading. A collector that died while the Pi was healthy would otherwise
  -- sit there showing a clean bill of health forever.
  if state.missing then
    add("")
    add("No status file yet. Is the collector running?", COLOR.crit, TEXT_SIZE)
    add("  " .. STATUS_FILE, COLOR.dim, TEXT_SIZE - 1)
  elseif state.err and not s then
    add("")
    add("!  " .. tostring(state.err), COLOR.crit, TEXT_SIZE)
  elseif state.stale then
    add("")
    add("!  Collector stopped updating (no data for " .. STALE_AFTER .. "s)", COLOR.stale, TEXT_SIZE)
    if s then add("   Showing the last known reading.", COLOR.dim, TEXT_SIZE) end
  end

  if s and type(d.checks) == "table" then
    for _, sec in ipairs(SECTIONS) do
      local rows = {}
      for _, chk in ipairs(d.checks) do
        if sec[2](tostring(chk.key)) then rows[#rows + 1] = chk end
      end
      if #rows > 0 then
        add("")
        add(sec[1], COLOR.head, TEXT_SIZE - 1)
        for _, chk in ipairs(rows) do
          local line = string.format("%-15s %s",
            tostring(chk.label or chk.key), tostring(chk.value or "--"))
          if chk.note and chk.note ~= "" then
            line = line .. "   " .. tostring(chk.note)
          end
          add(line, COLOR[chk.status] or COLOR.text, TEXT_SIZE)
        end
      end
    end

    add("")
    add("temp   " .. sparkline(series("temp", SPARK_LEN), SPARK_LEN), COLOR.text, TEXT_SIZE)
    add("load   " .. sparkline(series("load", SPARK_LEN), SPARK_LEN), COLOR.text, TEXT_SIZE)
    add("mem    " .. sparkline(series("mem", SPARK_LEN), SPARK_LEN), COLOR.text, TEXT_SIZE)
    add("disk   " .. sparkline(series("disk", SPARK_LEN), SPARK_LEN), COLOR.text, TEXT_SIZE)
  end

  add("")
  add("Option-P or Esc to close", COLOR.dim, TEXT_SIZE - 1)
  return out
end

--- Tear down every drawing object from the previous paint.
local function clearLayers()
  if not layers then return end
  for _, o in ipairs(layers) do pcall(function() o:delete() end) end
  layers = nil
end

--- Paint the popup at the top of the screen the pointer is on.
function M.draw()
  clearLayers()
  if not win then return end

  local lines = M.lines()
  local bodyH = #lines * LINE_H
  local totalH = bodyH + PAD * 2

  local screen = hs.screen.find(hs.mouse.absolutePosition()) or hs.screen.mainScreen()
  local frame = screen:frame()
  local x = math.floor(frame.x + (frame.w - WIDTH) / 2)
  -- Upper third of the screen: always visible, never under the pointer.
  local y = math.floor(frame.y + (frame.h - totalH) / 3)

  local made = {}
  local function keep(o) made[#made + 1] = o end

  local bg = hs.drawing.rectangle({ x = x, y = y, w = WIDTH, h = totalH })
  bg:setFillColor(BG)
  bg:setStrokeColor(BORDER)
  bg:setStrokeWidth(1)
  bg:setRoundedRectRadii(10, 10)
  bg:setLevel(hs.drawing.windowLevels.overlay)
  keep(bg)

  local ly = y + PAD
  for _, ln in ipairs(lines) do
    local o = hs.drawing.text({ x = x + PAD, y = ly, w = WIDTH - PAD * 2, h = LINE_H })
    o:setText(ln.text)
    o:setTextColor(ln.color or COLOR.text)
    o:setTextFont(FONT)
    o:setTextSize(ln.size or TEXT_SIZE)
    o:setLevel(hs.drawing.windowLevels.overlay)
    keep(o)
    ly = ly + LINE_H
  end

  for _, o in ipairs(made) do pcall(function() o:show() end) end
  layers = made
  return WIDTH, totalH
end

-- ---------------------------------------------------------------- lifecycle
--- Normalise the sample timestamp to seconds.
---
--- The daemon stamps `t` with Date.now(), which is milliseconds. Comparing that
--- straight against os.time(), which is seconds, yields a hugely negative age, so
--- `age > STALE_AFTER` is never true and a stale reading presents as healthy --
--- exactly the failure this widget exists to prevent. Anything above 1e11 is
--- milliseconds (that threshold is the year 5138 in seconds, and 1973 in ms).
local function epochSeconds(t)
  if type(t) ~= "number" then return nil end
  if t > 1e11 then return math.floor(t / 1000) end
  return t
end

--- Read the published status file. Cheap enough to call on every tick.
function M.refresh()
  local body = readFile(STATUS_FILE)
  if not body or body == "" then
    state.data = nil
    state.at = nil
    state.stale = true
    state.missing = true
    state.err = "No status file yet. Is the pimon collector running?"
    M.draw()
    return
  end
  state.missing = false

  local parsed = hs.json.decode(body)
  if type(parsed) ~= "table" then
    -- A partial read should not wipe a good reading; retry next tick.
    if not state.data then
      state.err = "Status file is not valid JSON yet."
      M.draw()
    end
    return
  end

  state.data = parsed
  local secs = epochSeconds(parsed.t)
  state.at = secs
  state.stale = (secs ~= nil and (os.time() - secs) > STALE_AFTER) or false
  if parsed.error and not parsed.summary then
    state.err = tostring(parsed.error)
  elseif state.stale then
    state.err = "Collector has not updated in over " .. STALE_AFTER .. "s"
  else
    state.err = nil
  end
  M.draw()
end

function M.close()
  if M.timer then M.timer:stop(); M.timer = nil end
  clearLayers()
  win = nil
end

function M.toggle()
  if win then M.close(); return false end
  win = true
  M.refresh()
  if not M.timer then M.timer = hs.timer.doEvery(REFRESH, M.refresh) end
  return true
end

function M.bindHotkey()
  if M.hotkey then M.hotkey:delete() end
  M.hotkey = hs.hotkey.bind(HOTKEY_MODS, HOTKEY_KEY, function() M.toggle() end)
  return M.hotkey
end

function M.start()
  M.bindHotkey()
  if M.esc then M.esc:delete() end
  M.esc = hs.hotkey.bind({}, "escape", function() M.close() end)
  return M
end

function M.stop()
  M.close()
  if M.timer then M.timer:stop(); M.timer = nil end
  if M.hotkey then M.hotkey:delete(); M.hotkey = nil end
  if M.esc then M.esc:delete(); M.esc = nil end
end

-- ------------------------------------------------- exposed for the test file
--- Point the widget at a different status file. Returns the previous path so a
--- caller can put it back -- the contract test runs inside this same Lua state
--- as the live config, so a test that repoints the widget and never restores it
--- leaves the user's own popup reading a temp file.
function M.setStatusFile(path)
  local prev = STATUS_FILE
  STATUS_FILE = path
  return prev
end

--- One-line health summary of the widget's current state (contract test).
function M.status()
  return {
    open = win ~= nil,
    worst = currentStatus(),
    stale = state.stale,
    err = state.err,
    at = state.at,
    headline = headline(),
    layers = layers and #layers or 0,
  }
end

-- Start on load. Requiring this file is the whole install step: a config that
-- ends in `require("pi-popup")` must end up with the hotkey actually bound,
-- and returning a module that quietly does nothing until someone calls start()
-- is the kind of thing that reads as "it doesn't work".
M.start()

return M
