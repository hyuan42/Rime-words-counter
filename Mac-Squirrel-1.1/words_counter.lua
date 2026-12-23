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

-- Unicode 17.0 PropList.txt 中的统一汉字，另含兼容汉字与中文数字〇。
local CJK_RANGES = {
    {0x4E00,  0x9FFF },
    {0x3007,  0x3007 },  -- 〇
    {0x3400,  0x4DBF },  -- 扩展 A
    {0xF900,  0xFA6D },
    {0xFA70,  0xFAD9 },
    {0x20000, 0x2A6DF},  -- 扩展 B
    {0x2A700, 0x2B81D},  -- 扩展 C、D
    {0x2B820, 0x2CEAD},  -- 扩展 E
    {0x2CEB0, 0x2EBE0},  -- 扩展 F
    {0x2EBF0, 0x2EE5D},  -- 扩展 I
    {0x2F800, 0x2FA1D},
    {0x30000, 0x3134A},  -- 扩展 G
    {0x31350, 0x33479},  -- 扩展 H、J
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

-- ============ 写入器：常驻句柄 + 失败缓冲 ============
local Writer = {}
Writer.__index = Writer

function Writer.new(path, plaintext)
    local self = setmetatable({}, Writer)
    self.path = path
    self.plaintext = plaintext
    self.handle = nil
    self.buffer = {}
    self:ensure_header()
    self:open()
    return self
end

function Writer:ensure_header()
    local f = io.open(self.path, "r")
    if f then
        f:close()
        return
    end
    ensure_dir(self.path)  -- 目录不存在时自动创建
    f = io.open(self.path, "w")
    if f then
        f:write("timestamp,chinese_count,text\n")
        f:close()
    end
end

function Writer:open()
    if self.handle then return true end
    local f, err = io.open(self.path, "a")
    if not f then
        if log and log.error then log.error("无法打开 CSV: " .. tostring(err)) end
        return false
    end
    f:setvbuf("line")
    self.handle = f
    return true
end

function Writer:close()
    if self.handle then
        self.handle:close()
        self.handle = nil
    end
end

function Writer:flush_buffer()
    if #self.buffer == 0 or not self.handle then return end
    for i = 1, #self.buffer do
        local ok = pcall(function() self.handle:write(self.buffer[i]) end)
        if not ok then return end
    end
    self.buffer = {}
end

function Writer:append(line)
    -- 若文件被删除，关闭旧句柄并重新创建（含表头）
    local check = io.open(self.path, "r")
    if check then
        check:close()
    else
        self:close()
        self:ensure_header()
    end
    if not self.handle and not self:open() then
        self.buffer[#self.buffer + 1] = line
        return
    end
    self:flush_buffer()
    local ok, err = pcall(function() self.handle:write(line) end)
    if not ok then
        if log and log.error then log.error("CSV 写入失败，缓存到内存: " .. tostring(err)) end
        self:close()
        self.buffer[#self.buffer + 1] = line
    end
end

-- ============ 主逻辑 ============
local function record(text, writer)
    if not text or text == "" then return end
    local n = count_cjk(text)
    if n == 0 then return end
    if writer.plaintext then
        writer:append(string.format("%s,%d,%s\n", get_timestamp(), n, csv_escape(text)))
    else
        writer:append(string.format("%s,%d,\n", get_timestamp(), n))
    end
end

-- 历史队列满后连续取相同的字，前后内容可能完全相同。
-- 此时仅在以词定字的处理函数内接受这条记录，避免把 Esc 取消当作提交。
local function selecting_character()
    local selector = package.loaded.select_character
    if type(selector) ~= "table" or not debug or not debug.getinfo then return false end
    local depth = 2
    while true do
        local frame = debug.getinfo(depth, "f")
        if not frame then return false end
        if frame.func == selector.func then return true end
        depth = depth + 1
    end
end

function M.init(env)
    local writer = Writer.new(default_csv_path(), ENABLE_PLAINTEXT)
    env.writer = writer
    local context = env.engine.context
    local before
    env.connection = context.commit_notifier:connect(function(ctx)
        before = nil
        record(ctx:get_commit_text(), writer)
    end)

    -- 以词定字直接提交后清空输入，只有 commit_history 的 raw 记录可见。
    -- 普通选词已由上面的回调处理，取消输入时历史相同。
    env.update = context.update_notifier:connect(function(ctx)
        local history = ctx.commit_history
        if ctx.input ~= "" then
            before = before or history:repr()
        elseif before then
            local previous = before
            before = nil
            local last = history:back()
            if last and last.type == "raw" and (previous ~= history:repr() or selecting_character()) then
                record(last.text, writer)
            end
        end
    end)
end

function M.fini(env)
    if env.update then env.update:disconnect() end
    if env.connection then env.connection:disconnect() end
    if env.writer then env.writer:close() end
end

return M
