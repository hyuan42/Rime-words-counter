--[[

版本: 字数统计工具 v1.1
作者: hyuan
Github仓库: https://github.com/hyuan42/Rime-words-counter
时间: 2026-06-26

脚本功能：将输入法上屏的汉字个数和时间戳追加到本地 CSV。

开启明文模式，把 ENABLE_PLAINTEXT 改成 true。

--]]

local CUSTOM_CSV_PATH  = nil    -- 自定义路径，nil = 自动
local ENABLE_PLAINTEXT = false  -- true = 第三列记录上屏原文

local M = {}

-- ============ CJK 区段（按 Unicode 14.0） ============
local CJK_RANGES = {
    {0x3400,  0x4DBF },   -- CJK Unified Ideographs Extension A
    {0x4E00,  0x9FFF },   -- CJK Unified Ideographs
    {0xF900,  0xFAFF },   -- CJK Compatibility Ideographs
    {0x20000, 0x2A6DF},   -- CJK Extension B
    {0x2A700, 0x2EBEF},   -- CJK Extension C / D / E / F
    {0x2F800, 0x2FA1F},   -- CJK Compatibility Supplement
    {0x30000, 0x323AF},   -- CJK Extension G / H
}

local function is_cjk(c)
    for i = 1, #CJK_RANGES do
        local r = CJK_RANGES[i]
        if c >= r[1] and c <= r[2] then return true end
    end
    return false
end

local function count_cjk(text)
    local n = 0
    for _, c in utf8.codes(text) do
        if is_cjk(c) then n = n + 1 end
    end
    return n
end

local function get_timestamp()
    return os.date("%Y-%m-%d %H:%M:%S")
end

-- ============ 路径解析 ============
local function detect_platform()
    return package.config:sub(1, 1) == "\\" and "windows" or "unix"
end

local function default_csv_path()
    if CUSTOM_CSV_PATH and CUSTOM_CSV_PATH ~= "" then
        return CUSTOM_CSV_PATH
    end
    if detect_platform() == "windows" then
        local appdata = os.getenv("APPDATA") or "C:\\"
        return appdata .. "\\Rime\\py_wordscounter\\words_input.csv"
    else
        local home = os.getenv("HOME") or ""
        return home .. "/Library/Rime/py_wordscounter/words_input.csv"
    end
end

-- ============ 目录创建：确保 CSV 父目录存在 ============
local function ensure_dir(filepath)
    local dir = filepath:match("^(.*)[/\\][^/\\]*$")
    if not dir or dir == "" then return end
    if detect_platform() == "windows" then
        os.execute('mkdir "' .. dir .. '" 2>nul')
    else
        os.execute('mkdir -p "' .. dir .. '"')
    end
end

-- ============ CSV 字段转义：将文本中的双引号替换，用双引号包裹包含逗号/换行的字段 ============
local function csv_escape(s)
    if s:find('[,"\n\r]') then
        return '"' .. s:gsub('"', '""') .. '"'
    end
    return s
end

-- 每次上屏重新打开路径，避免轮换后仍写入旧文件。
local Writer = {}
Writer.__index = Writer

function Writer.new(path, plaintext)
    ensure_dir(path)
    return setmetatable({path = path, plaintext = plaintext, buffer = {}}, Writer)
end

function Writer:flush_buffer()
    if #self.buffer == 0 then return end
    -- 先标记写入，再打开 CSV。Python 轮换后等本次写入结束再结算旧文件。
    local marker = self.path .. ".writing"
    local guard = io.open(marker, "w")
    if not guard then return end
    guard:close()
    local f, err = io.open(self.path, "a+")
    if f then
        local data = table.concat(self.buffer)
        if f:seek("end") == 0 then
            data = "timestamp,chinese_count,text\n" .. data
        end
        local written, reason = f:write(data)
        local closed, close_error = f:close()
        if written and closed then
            self.buffer = {}
        else
            err = reason or close_error
        end
    end
    os.remove(marker)
    if err and log then log.error("CSV 写入失败: " .. tostring(err)) end
end

function Writer:append(line)
    self.buffer[#self.buffer + 1] = line
    self:flush_buffer()
end

-- ============ 主逻辑 ============
local function on_commit(context, writer)
    local text = context:get_commit_text()
    if not text or text == "" then return end
    local n = count_cjk(text)
    if n == 0 then return end
    if writer.plaintext then
        writer:append(string.format("%s,%d,%s\n", get_timestamp(), n, csv_escape(text)))
    else
        writer:append(string.format("%s,%d,\n", get_timestamp(), n))
    end
end

function M.init(env)
    local writer = Writer.new(default_csv_path(), ENABLE_PLAINTEXT)
    env.writer = writer
    env.connection = env.engine.context.commit_notifier:connect(function(context)
        on_commit(context, writer)
    end)
end

function M.func(key, env)
    return 2  -- kNoop：只监听上屏，按键交给后续处理器
end

function M.fini(env)
    if env.connection then env.connection:disconnect() end
    if env.writer then env.writer:flush_buffer() end
end

return M
