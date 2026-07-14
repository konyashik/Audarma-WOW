-- ChatBridge: кодирует сообщения чата в сетку цветных пикселей, которую
-- читает внешний переводчик (wow_translator). Без OCR и файлов.
--
-- Команды:
--   /chatbridge            — показать/спрятать полоску
--   /chatbridge unlock     — разблокировать (таскается мышью), lock — зафиксировать
--   /chatbridge size C R   — размер в ячейках (колонки, ряды), напр. 220 3
--   /chatbridge cell N     — размер ячейки в пикселях (3..12)
--   /chatbridge wide|line|vert — пресеты: 110x6, 220x3, 6x110
--   /chatbridge pos        — напечатать команду позиции для переводчика
--   /chatbridge reset      — сбросить всё по умолчанию
--
-- Протокол (v1): ячейка 1 — маджента, 2 — зелёный (маркеры);
--   ячейка 3: (cols_hi, cols_lo, rows_hi), ячейка 4: (rows_lo, версия, 0);
--   дальше поток байтов нибблами (16 уровней/канал, 3 ниббла на ячейку):
--   'C' 'B' seq len_hi len_lo <payload> xor
--   payload: сообщения через \2, поля через \1: id\1тип\1цвет\1ник\1текст

local DEFAULTS = { cols = 110, rows = 6, cell = 5, hidden = false,
                   locked = true, minimapPos = 220 }

local f = CreateFrame("Frame", "ChatBridgeFrame", UIParent)
f:SetFrameStrata("TOOLTIP")
f:SetFrameLevel(9999)
f:SetMovable(true)
f:SetClampedToScreen(true)
f:RegisterForDrag("LeftButton")

local bg = f:CreateTexture(nil, "BACKGROUND")
bg:SetAllPoints(f)
bg:SetColorTexture(0, 0, 0, 1)

-- зелёная подсветка, когда полоска разблокирована и её можно таскать
local unlockGlow = f:CreateTexture(nil, "BORDER")
unlockGlow:SetAllPoints(f)
unlockGlow:SetColorTexture(0.2, 0.9, 0.4, 0.35)
unlockGlow:Hide()

local DB
local cells = {}
local COLS, ROWS, CELL = DEFAULTS.cols, DEFAULTS.rows, DEFAULTS.cell
local queue, nextId, seq, dirty = {}, 1, 0, false
local chanNames = {}

local function maxPayload()
    return math.floor((COLS * ROWS - 4) * 3 / 2) - 6
end

local function rescale()
    -- 1 юнит фрейма == 1 физический пиксель при любом масштабе интерфейса
    local _, physH = GetPhysicalScreenSize()
    f:SetScale((768 / physH) / UIParent:GetEffectiveScale())
end

local function setCell(t, n1, n2, n3)
    t:SetColorTexture(n1 * 17 / 255, n2 * 17 / 255, n3 * 17 / 255, 1)
end

local function build()
    COLS, ROWS, CELL = DB.cols, DB.rows, DB.cell
    for _, t in ipairs(cells) do
        t:Hide()
    end
    f:SetSize(COLS * CELL + 4, ROWS * CELL + 4)
    local need = COLS * ROWS
    for i = #cells + 1, need do
        cells[i] = f:CreateTexture(nil, "OVERLAY")
    end
    for i = 0, need - 1 do
        local t = cells[i + 1]
        t:ClearAllPoints()
        t:SetSize(CELL, CELL)
        t:SetPoint("TOPLEFT", f, "TOPLEFT",
            2 + (i % COLS) * CELL, -(2 + math.floor(i / COLS) * CELL))
        t:SetColorTexture(0, 0, 0, 1)
        t:Show()
    end
    cells[1]:SetColorTexture(1, 0, 1, 1)
    cells[2]:SetColorTexture(0, 1, 0, 1)
    setCell(cells[3], math.floor(COLS / 16), COLS % 16, math.floor(ROWS / 16))
    setCell(cells[4], ROWS % 16, 1, 0) -- версия протокола = 1
    dirty = true
end

local function restorePos()
    f:ClearAllPoints()
    if DB.point then
        f:SetPoint(DB.point[1], UIParent, DB.point[2], DB.point[3], DB.point[4])
    else
        f:SetPoint("TOPLEFT", UIParent, "TOPLEFT", 0, 0)
    end
end

local function posCommand()
    local eff = f:GetEffectiveScale()
    local _, physH = GetPhysicalScreenSize()
    local x = math.floor((f:GetLeft() or 0) * eff + 0.5) + 2
    local y = math.floor(physH - (f:GetTop() or 0) * eff + 0.5) + 2
    return string.format("/cbpos %d %d %d %d %d", x, y, CELL, COLS, ROWS)
end

local function announce()
    print("|cff69ccf0ChatBridge|r: " .. posCommand()
        .. " |cff888888— вставь в переводчик, если мост не нашёлся сам|r")
end

local function payloadText()
    return table.concat(queue, "\2")
end

local function push(mtype, sender, colorHex, text)
    text = tostring(text or "")
        :gsub("|H.-|h(.-)|h", "%1")
        :gsub("|c%x%x%x%x%x%x%x%x", "")
        :gsub("|r", "")
        :gsub("[\1\2]", " ")
    sender = tostring(sender or ""):gsub("[\1\2]", " ")
    queue[#queue + 1] = table.concat({ nextId, mtype, colorHex or "", sender, text }, "\1")
    nextId = nextId + 1
    while #queue > 1 and #payloadText() > maxPayload() do
        table.remove(queue, 1)
    end
    dirty = true
end

local function paint()
    seq = (seq + 1) % 256
    local payload = payloadText()
    if #payload > maxPayload() then
        payload = payload:sub(1, maxPayload())
    end
    local bytes = { 67, 66, seq, math.floor(#payload / 256), #payload % 256 }
    local sum = 0
    for i = 1, #payload do
        local b = payload:byte(i)
        bytes[#bytes + 1] = b
        sum = bit.bxor(sum, b)
    end
    bytes[#bytes + 1] = sum

    local nib = {}
    for _, b in ipairs(bytes) do
        nib[#nib + 1] = math.floor(b / 16)
        nib[#nib + 1] = b % 16
    end
    while #nib % 3 ~= 0 do
        nib[#nib + 1] = 0
    end

    local ci = 5 -- данные после 2 маркеров и 2 ячеек геометрии
    for i = 1, #nib, 3 do
        local t = cells[ci]
        if not t then break end
        setCell(t, nib[i], nib[i + 1], nib[i + 2])
        ci = ci + 1
    end
    for j = ci, COLS * ROWS do
        cells[j]:SetColorTexture(0, 0, 0, 1)
    end
end

local TYPES = {
    CHAT_MSG_SAY = "SAY",
    CHAT_MSG_YELL = "YELL",
    CHAT_MSG_GUILD = "GUILD",
    CHAT_MSG_OFFICER = "OFFICER",
    CHAT_MSG_PARTY = "PARTY",
    CHAT_MSG_PARTY_LEADER = "PARTY",
    CHAT_MSG_RAID = "RAID",
    CHAT_MSG_RAID_LEADER = "RAID",
    CHAT_MSG_RAID_WARNING = "RAID_WARNING",
    CHAT_MSG_WHISPER = "WHISPER",
    CHAT_MSG_CHANNEL = "CHANNEL",
    CHAT_MSG_EMOTE = "EMOTE",
}

for ev in pairs(TYPES) do
    f:RegisterEvent(ev)
end
f:RegisterEvent("PLAYER_LOGIN")
f:RegisterEvent("UI_SCALE_CHANGED")
f:RegisterEvent("DISPLAY_SIZE_CHANGED")

f:SetScript("OnEvent", function(_, event, ...)
    if event == "PLAYER_LOGIN" then
        ChatBridgeDB = ChatBridgeDB or {}
        DB = ChatBridgeDB
        for k, v in pairs(DEFAULTS) do
            if DB[k] == nil then DB[k] = v end
        end
        rescale()
        restorePos()
        build()
        f:EnableMouse(not DB.locked)
        if DB.hidden then f:Hide() end
        print("|cff69ccf0ChatBridge|r: мост активен ("
            .. COLS .. "x" .. ROWS .. "). /chatbridge — команды")
        return
    end
    if event == "UI_SCALE_CHANGED" or event == "DISPLAY_SIZE_CHANGED" then
        rescale()
        return
    end
    local text, sender = ...
    local mtype = TYPES[event]
    if mtype == "CHANNEL" then
        local idx = select(8, ...) or 0
        local base = tostring(select(9, ...) or "")
        if base == "" then
            base = tostring(select(4, ...) or ""):gsub("^%d+%.%s*", "")
        end
        if base == "" and idx and idx ~= 0 then
            local _, name = GetChannelName(idx)
            base = tostring(name or "")
        end
        if base == "" then
            base = chanNames[idx] or ""
        else
            chanNames[idx] = base
        end
        base = base:gsub("[:\1\2]", " ")
        mtype = "CHANNEL:" .. idx .. ":" .. base
    end
    local colorHex = ""
    local guid = select(12, ...)
    if guid and guid ~= "" then
        local _, cls = GetPlayerInfoByGUID(guid)
        local c = cls and RAID_CLASS_COLORS and RAID_CLASS_COLORS[cls]
        if c then
            colorHex = string.format("%02x%02x%02x", c.r * 255, c.g * 255, c.b * 255)
        end
    end
    push(mtype, Ambiguate(sender or "", "none"), colorHex, text or "")
end)

f:SetScript("OnDragStart", function()
    if not DB.locked then f:StartMoving() end
end)
f:SetScript("OnDragStop", function()
    f:StopMovingOrSizing()
    local p, _, rp, x, y = f:GetPoint(1)
    DB.point = { p, rp, x, y }
    announce()
end)

local elapsed = 0
f:SetScript("OnUpdate", function(_, e)
    elapsed = elapsed + e
    if elapsed >= 0.25 then
        elapsed = 0
        if dirty then
            dirty = false
            paint()
        end
    end
end)

local function setSize(cols, rows)
    DB.cols = math.max(4, math.min(240, cols))
    DB.rows = math.max(2, math.min(240, rows))
    while DB.cols * DB.rows > 4000 do
        DB.rows = DB.rows - 1
    end
    build()
    announce()
end

SLASH_CHATBRIDGE1 = "/chatbridge"
SlashCmdList.CHATBRIDGE = function(msg)
    msg = (msg or ""):lower():gsub("^%s+", "")
    local cmd, a, b = msg:match("^(%S*)%s*(%S*)%s*(%S*)")
    if cmd == "" then
        f:SetShown(not f:IsShown())
        DB.hidden = not f:IsShown()
        print("|cff69ccf0ChatBridge|r: " .. (f:IsShown() and "включён" or "выключен"))
    elseif cmd == "unlock" then
        DB.locked = false
        f:EnableMouse(true)
        unlockGlow:Show()
        print("|cff69ccf0ChatBridge|r: тащи полоску мышью; /chatbridge lock — зафиксировать")
    elseif cmd == "lock" then
        DB.locked = true
        f:EnableMouse(false)
        unlockGlow:Hide()
        announce()
    elseif cmd == "config" then
        ChatBridgeConfig:SetShown(not ChatBridgeConfig:IsShown())
    elseif cmd == "size" and tonumber(a) and tonumber(b) then
        setSize(tonumber(a), tonumber(b))
    elseif cmd == "cell" and tonumber(a) then
        DB.cell = math.max(3, math.min(12, tonumber(a)))
        build()
        announce()
    elseif cmd == "wide" then
        setSize(110, 6)
    elseif cmd == "line" then
        setSize(220, 3)
    elseif cmd == "vert" then
        setSize(6, 110)
    elseif cmd == "reset" then
        for k, v in pairs(DEFAULTS) do DB[k] = v end
        DB.point = nil
        restorePos()
        rescale()
        build()
        f:EnableMouse(false)
        unlockGlow:Hide()
        f:Show()
        announce()
    elseif cmd == "pos" then
        announce()
    else
        print("|cff69ccf0ChatBridge|r: /chatbridge [unlock|lock|size C R|cell N|wide|line|vert|pos|reset]")
    end
end

-- ---------- иконка у миникарты и окно настроек ----------

local cfgFrame
local colsSlider, rowsSlider, cellSlider

local rebuildPending
local function requestBuild()
    if rebuildPending then return end
    rebuildPending = true
    C_Timer.After(0.2, function()
        rebuildPending = false
        build()
    end)
end

local function clampArea(changed)
    while DB.cols * DB.rows > 4000 do
        if changed == "cols" then
            DB.rows = DB.rows - 1
        else
            DB.cols = DB.cols - 2
        end
    end
end

-- кнопка на миникарте
local mmb = CreateFrame("Button", "ChatBridgeMinimapButton", Minimap)
mmb:SetSize(26, 26)
mmb:SetFrameStrata("MEDIUM")
mmb:SetFrameLevel(8)
mmb:RegisterForClicks("LeftButtonUp", "RightButtonUp")
mmb:RegisterForDrag("LeftButton")

-- кнопку рисуем цветными квадратами (не зависит от файлов текстур):
-- мини-версия нашей пиксельной полоски
local mmbBorder = mmb:CreateTexture(nil, "BACKGROUND", nil, -1)
mmbBorder:SetPoint("CENTER")
mmbBorder:SetSize(22, 22)
mmbBorder:SetColorTexture(0.4, 0.45, 0.62, 1)

local mmbBg = mmb:CreateTexture(nil, "BACKGROUND", nil, 0)
mmbBg:SetPoint("CENTER")
mmbBg:SetSize(20, 20)
mmbBg:SetColorTexture(0.05, 0.05, 0.08, 1)

local dotColors = {
    { 1, 0, 1 }, { 0, 1, 0 },
    { 0.91, 0.69, 0.3 }, { 0.36, 0.62, 0.85 },
}
local dotOffsets = { { -4, 4 }, { 4, 4 }, { -4, -4 }, { 4, -4 } }
for i = 1, 4 do
    local d = mmb:CreateTexture(nil, "ARTWORK")
    d:SetSize(6, 6)
    d:SetPoint("CENTER", dotOffsets[i][1], dotOffsets[i][2])
    d:SetColorTexture(dotColors[i][1], dotColors[i][2], dotColors[i][3], 1)
end

local mmbHl = mmb:CreateTexture(nil, "HIGHLIGHT")
mmbHl:SetPoint("CENTER")
mmbHl:SetSize(22, 22)
mmbHl:SetColorTexture(1, 1, 1, 0.18)

local function mmbUpdatePos()
    local angle = math.rad((DB and DB.minimapPos) or 220)
    mmb:ClearAllPoints()
    mmb:SetPoint("CENTER", Minimap, "CENTER",
        math.cos(angle) * 80, math.sin(angle) * 80)
end

mmb:SetScript("OnDragStart", function(self)
    self:SetScript("OnUpdate", function()
        local mx, my = Minimap:GetCenter()
        local cx, cy = GetCursorPosition()
        local scale = Minimap:GetEffectiveScale()
        DB.minimapPos = math.deg(math.atan2(cy / scale - my, cx / scale - mx))
        mmbUpdatePos()
    end)
end)
mmb:SetScript("OnDragStop", function(self)
    self:SetScript("OnUpdate", nil)
end)
mmb:SetScript("OnEnter", function(self)
    GameTooltip:SetOwner(self, "ANCHOR_LEFT")
    GameTooltip:AddLine("ChatBridge")
    GameTooltip:AddLine("ЛКМ — настройки, ПКМ — вкл/выкл полоску", 0.8, 0.8, 0.8)
    GameTooltip:Show()
end)
mmb:SetScript("OnLeave", function()
    GameTooltip:Hide()
end)
mmb:SetScript("OnClick", function(_, button)
    if button == "RightButton" then
        f:SetShown(not f:IsShown())
        DB.hidden = not f:IsShown()
    else
        cfgFrame:SetShown(not cfgFrame:IsShown())
    end
end)

-- окно настроек
cfgFrame = CreateFrame("Frame", "ChatBridgeConfig", UIParent, "BackdropTemplate")
cfgFrame:SetSize(300, 320)
cfgFrame:SetPoint("CENTER")
cfgFrame:SetFrameStrata("DIALOG")
cfgFrame:SetBackdrop({
    bgFile = "Interface\\Buttons\\WHITE8x8",
    edgeFile = "Interface\\Buttons\\WHITE8x8",
    edgeSize = 1,
})
cfgFrame:SetBackdropColor(0.07, 0.07, 0.1, 0.96)
cfgFrame:SetBackdropBorderColor(0.3, 0.35, 0.5, 1)
cfgFrame:EnableMouse(true)
cfgFrame:SetMovable(true)
cfgFrame:RegisterForDrag("LeftButton")
cfgFrame:SetScript("OnDragStart", cfgFrame.StartMoving)
cfgFrame:SetScript("OnDragStop", cfgFrame.StopMovingOrSizing)
cfgFrame:Hide()
tinsert(UISpecialFrames, "ChatBridgeConfig") -- закрытие по Esc

local title = cfgFrame:CreateFontString(nil, "OVERLAY", "GameFontNormalLarge")
title:SetPoint("TOP", 0, -12)
title:SetText("ChatBridge")

local closeBtn = CreateFrame("Button", nil, cfgFrame, "UIPanelCloseButton")
closeBtn:SetPoint("TOPRIGHT", 2, 2)

local unlockCB = CreateFrame("CheckButton", "ChatBridgeUnlockCB", cfgFrame,
    "UICheckButtonTemplate")
unlockCB:SetPoint("TOPLEFT", 14, -36)
_G["ChatBridgeUnlockCBText"]:SetText("Двигать полоску (тащи её мышью)")
unlockCB:SetScript("OnClick", function(self)
    DB.locked = not self:GetChecked()
    f:EnableMouse(not DB.locked)
    unlockGlow:SetShown(not DB.locked)
    if DB.locked then
        announce()
    end
end)

local function makeSlider(name, label, y, minv, maxv, step, getf, setf)
    local s = CreateFrame("Slider", name, cfgFrame, "OptionsSliderTemplate")
    s:SetPoint("TOPLEFT", 20, y)
    s:SetWidth(258)
    s:SetMinMaxValues(minv, maxv)
    s:SetValueStep(step)
    s:SetObeyStepOnDrag(true)
    _G[name .. "Low"]:SetText(minv)
    _G[name .. "High"]:SetText(maxv)
    s.label = _G[name .. "Text"]
    s.updating = false
    s:SetScript("OnValueChanged", function(self, v)
        v = math.floor(v + 0.5)
        self.label:SetText(label .. ": " .. v)
        if self.updating then return end
        setf(v)
    end)
    s.refresh = function()
        s.updating = true
        s:SetValue(getf())
        s.label:SetText(label .. ": " .. getf())
        s.updating = false
    end
    return s
end

colsSlider = makeSlider("ChatBridgeColsSlider", "Столбцы", -96, 4, 240, 2,
    function() return DB.cols end,
    function(v)
        DB.cols = v
        clampArea("cols")
        rowsSlider.refresh()
        requestBuild()
    end)

rowsSlider = makeSlider("ChatBridgeRowsSlider", "Строки", -146, 2, 120, 1,
    function() return DB.rows end,
    function(v)
        DB.rows = v
        clampArea("rows")
        colsSlider.refresh()
        requestBuild()
    end)

cellSlider = makeSlider("ChatBridgeCellSlider", "Размер точки", -196, 3, 10, 1,
    function() return DB.cell end,
    function(v)
        DB.cell = v
        requestBuild()
    end)

local function presetBtn(text, x, cols, rows)
    local b = CreateFrame("Button", nil, cfgFrame, "UIPanelButtonTemplate")
    b:SetSize(86, 22)
    b:SetPoint("TOPLEFT", x, -238)
    b:SetText(text)
    b:SetScript("OnClick", function()
        DB.cols, DB.rows = cols, rows
        colsSlider.refresh()
        rowsSlider.refresh()
        requestBuild()
    end)
end
presetBtn("Широкая", 14, 110, 6)
presetBtn("Тонкая", 106, 220, 3)
presetBtn("Вертикаль", 198, 6, 110)

-- окно «скопируй команду»: EditBox с выделенным текстом, Ctrl+C — и готово
local copyFrame = CreateFrame("Frame", "ChatBridgeCopy", UIParent, "BackdropTemplate")
copyFrame:SetSize(430, 92)
copyFrame:SetPoint("CENTER", 0, 120)
copyFrame:SetFrameStrata("FULLSCREEN_DIALOG")
copyFrame:SetBackdrop({
    bgFile = "Interface\\Buttons\\WHITE8x8",
    edgeFile = "Interface\\Buttons\\WHITE8x8",
    edgeSize = 1,
})
copyFrame:SetBackdropColor(0.07, 0.07, 0.1, 0.97)
copyFrame:SetBackdropBorderColor(0.3, 0.35, 0.5, 1)
copyFrame:Hide()
tinsert(UISpecialFrames, "ChatBridgeCopy")

local copyTitle = copyFrame:CreateFontString(nil, "OVERLAY", "GameFontNormal")
copyTitle:SetPoint("TOP", 0, -12)
copyTitle:SetText("Ctrl+C — скопировать, потом вставь в переводчик")

local copyBox = CreateFrame("EditBox", "ChatBridgeCopyBox", copyFrame,
    "InputBoxTemplate")
copyBox:SetSize(390, 24)
copyBox:SetPoint("TOP", 4, -38)
copyBox:SetAutoFocus(false)
copyBox:SetScript("OnEscapePressed", function() copyFrame:Hide() end)
copyBox:SetScript("OnEnterPressed", function() copyFrame:Hide() end)

local copyHint = copyFrame:CreateFontString(nil, "OVERLAY", "GameFontDisableSmall")
copyHint:SetPoint("BOTTOM", 0, 10)
copyHint:SetText("Enter или Esc — закрыть")

local function showCopy(text)
    copyFrame:Show()
    copyBox:SetText(text)
    copyBox:SetFocus()
    copyBox:HighlightText()
end

local posBtn = CreateFrame("Button", nil, cfgFrame, "UIPanelButtonTemplate")
posBtn:SetSize(180, 22)
posBtn:SetPoint("TOPLEFT", 14, -268)
posBtn:SetText("Команда позиции")
posBtn:SetScript("OnClick", function()
    showCopy(posCommand())
end)

local hint = cfgFrame:CreateFontString(nil, "OVERLAY", "GameFontDisableSmall")
hint:SetPoint("TOPLEFT", 16, -294)
hint:SetJustifyH("LEFT")
hint:SetText("Команду /cbpos вставь в переводчик, если мост не нашёлся сам")

cfgFrame:SetScript("OnShow", function()
    unlockCB:SetChecked(not DB.locked)
    colsSlider.refresh()
    rowsSlider.refresh()
    cellSlider.refresh()
end)

-- инициализация после загрузки SavedVariables
local initFrame = CreateFrame("Frame")
initFrame:RegisterEvent("PLAYER_LOGIN")
initFrame:SetScript("OnEvent", function()
    mmbUpdatePos()
    unlockGlow:SetShown(not DB.locked)
end)

-- ---------- отправка из аддона: хоткей -> Ctrl+V -> ушло ----------
-- Поле открывается хоткеем (Назначение клавиш -> ChatBridge) или /cbsend.
-- Вставка из буфера отправляется сразу, без Enter. Каждое сообщение --
-- физические нажатия игрока, никакой автоматизации.

local send = CreateFrame("EditBox", "ChatBridgeSendBox", UIParent,
    "InputBoxTemplate")
send:SetSize(440, 28)
send:SetPoint("BOTTOM", UIParent, "BOTTOM", 0, 220)
send:SetFrameStrata("FULLSCREEN_DIALOG")
send:SetAutoFocus(false)
send:Hide()

local sendHint = send:CreateFontString(nil, "OVERLAY", "GameFontDisableSmall")
sendHint:SetPoint("BOTTOM", send, "TOP", 0, 4)
sendHint:SetText("Ctrl+V — вставить и отправить, Esc — закрыть")

local CHAT_MAP = {
    ["/s"] = "SAY", ["/say"] = "SAY",
    ["/y"] = "YELL", ["/yell"] = "YELL",
    ["/g"] = "GUILD", ["/gu"] = "GUILD", ["/guild"] = "GUILD",
    ["/o"] = "OFFICER", ["/officer"] = "OFFICER",
    ["/p"] = "PARTY", ["/party"] = "PARTY",
    ["/ra"] = "RAID", ["/raid"] = "RAID",
    ["/rw"] = "RAID_WARNING",
    ["/e"] = "EMOTE", ["/em"] = "EMOTE",
}

local function parseAndSend(text)
    text = (text or ""):gsub("^%s+", ""):gsub("%s+$", "")
    if text == "" then return end
    local cmd, rest = text:match("^(/%S+)%s*(.*)$")
    if not cmd then
        SendChatMessage(text, "SAY")
        return
    end
    cmd = cmd:lower()
    local num = cmd:match("^/(%d+)$")
    if num then
        if rest ~= "" then
            SendChatMessage(rest, "CHANNEL", nil, tonumber(num))
        end
        return
    end
    if cmd == "/w" or cmd == "/whisper" then
        local target, msg = rest:match("^(%S+)%s+(.+)$")
        if target and msg then
            SendChatMessage(msg, "WHISPER", nil, target)
        end
        return
    end
    local ctype = CHAT_MAP[cmd]
    if ctype and rest ~= "" then
        SendChatMessage(rest, ctype)
        return
    end
    print("|cff69ccf0ChatBridge|r: не понял команду " .. cmd
        .. " — отправь вручную")
end

local prevLen = 0
send:SetScript("OnShow", function(self)
    self:SetText("")
    prevLen = 0
    self:SetFocus()
end)
send:SetScript("OnTextChanged", function(self, userInput)
    local t = self:GetText()
    if userInput and #t - prevLen > 3 then
        self:Hide() -- вставка из буфера: отправляем сразу
        parseAndSend(t)
        prevLen = 0
        return
    end
    prevLen = #t
end)
send:SetScript("OnEnterPressed", function(self)
    local t = self:GetText()
    self:Hide()
    parseAndSend(t)
end)
send:SetScript("OnEscapePressed", function(self)
    self:Hide()
end)

function ChatBridge_OpenSend()
    send:SetShown(not send:IsShown())
end

BINDING_HEADER_CHATBRIDGE = "ChatBridge"
BINDING_NAME_CHATBRIDGE_SEND = "Вставить перевод и отправить"

SLASH_CBSEND1 = "/cbsend"
SlashCmdList.CBSEND = ChatBridge_OpenSend
