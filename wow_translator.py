# -*- coding: utf-8 -*-
"""
WoW Chat Translator — оверлей-переводчик чата для WoW (и любой другой игры).

Вариант «без аддона»: приложение периодически снимает выбранную область экрана
(окно чата), распознаёт текст встроенным в Windows OCR, переводит новые строки
через Google Translate и показывает перевод в окне поверх игры.

Обратное направление: пишешь по-русски в поле внизу, Enter — английский перевод
копируется в буфер обмена, в игре остаётся нажать Ctrl+V.

Игра должна работать в оконном/безрамочном режиме, иначе оверлей не будет виден.

Зависимости: pillow, deep-translator, winrt-runtime, winrt-Windows.Media.Ocr,
winrt-Windows.Graphics.Imaging, winrt-Windows.Storage.Streams,
winrt-Windows.Globalization, winrt-Windows.Foundation.
"""

import asyncio
import ctypes
import difflib
from ctypes import wintypes
import json
import os
import queue
import re
import sys
import threading
import time
from collections import deque
from pathlib import Path

# До создания окон — иначе на мониторах с масштабированием координаты tkinter
# не совпадут с пикселями скриншота.
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass

import tkinter as tk
from tkinter import filedialog, font as tkfont

import logging
import logging.handlers
import math

from PIL import Image, ImageChops, ImageDraw, ImageGrab, ImageOps, ImageTk

log = logging.getLogger("wowtr")

APP_VERSION = "1.0.0"
GITHUB_REPO = "konyashik/Audarma-WOW"
RELEASES_URL = f"https://github.com/{GITHUB_REPO}/releases"


def _ver_tuple(s):
    nums = re.findall(r"\d+", s or "")
    return tuple(int(x) for x in nums[:4]) or (0,)


# ---------- глобальный хоткей (кроссплатформенный) ----------
# Модификаторы — физические клавиши (в Qt отключаем swap Ctrl/Cmd на Mac):
# ctrl=Control, alt=Option/Alt, shift=Shift, meta=Win/Cmd.

def default_hotkey():
    if IS_MAC:
        return {"ctrl": False, "alt": True, "shift": False, "meta": True,
                "key": "T"}  # Cmd+Option+T
    return {"ctrl": True, "alt": True, "shift": False, "meta": False,
            "key": "T"}  # Ctrl+Alt+T


def normalize_hotkey(hk):
    d = default_hotkey()
    if isinstance(hk, dict) and hk.get("key"):
        d = {"ctrl": bool(hk.get("ctrl")), "alt": bool(hk.get("alt")),
             "shift": bool(hk.get("shift")), "meta": bool(hk.get("meta")),
             "key": str(hk["key"]).upper()[:12]}
        if not any((d["ctrl"], d["alt"], d["shift"], d["meta"])):
            d["ctrl"] = True  # хотя бы один модификатор
    return d


def hotkey_label(hk):
    hk = normalize_hotkey(hk)
    if IS_MAC:
        parts = ([("⌃" if hk["ctrl"] else "")] + [("⌥" if hk["alt"] else "")]
                 + [("⇧" if hk["shift"] else "")] + [("⌘" if hk["meta"] else "")])
        return "".join(p for p in parts if p) + hk["key"]
    parts = [n for n, on in (("Ctrl", hk["ctrl"]), ("Alt", hk["alt"]),
                             ("Shift", hk["shift"]), ("Win", hk["meta"]))
             if on]
    return "+".join(parts + [hk["key"]])


def hotkey_qtstring(hk):
    """Строка для QKeySequence: 'Ctrl+Alt+T' (Meta = Cmd/Win)."""
    hk = normalize_hotkey(hk)
    parts = [n for n, on in (("Ctrl", hk["ctrl"]), ("Alt", hk["alt"]),
                             ("Shift", hk["shift"]), ("Meta", hk["meta"]))
             if on]
    return "+".join(parts + [hk["key"]])


_VK_FKEYS = {f"F{i}": 0x6F + i for i in range(1, 13)}


def win_hotkey_parts(hk):
    """(mods, vk) для RegisterHotKey."""
    hk = normalize_hotkey(hk)
    MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN = 0x1, 0x2, 0x4, 0x8
    mods = ((MOD_CONTROL if hk["ctrl"] else 0)
            | (MOD_ALT if hk["alt"] else 0)
            | (MOD_SHIFT if hk["shift"] else 0)
            | (MOD_WIN if hk["meta"] else 0))
    key = hk["key"]
    vk = _VK_FKEYS.get(key, ord(key[0]) if key else ord("T"))
    return mods, vk


def mac_hotkey_string(hk):
    """Строка для pynput.GlobalHotKeys, напр. '<cmd>+<alt>+t'."""
    hk = normalize_hotkey(hk)
    mods = []
    if hk["ctrl"]:
        mods.append("<ctrl>")
    if hk["alt"]:
        mods.append("<alt>")
    if hk["shift"]:
        mods.append("<shift>")
    if hk["meta"]:
        mods.append("<cmd>")
    key = hk["key"]
    key = _MAC_FKEY(key) if key in _VK_FKEYS else key.lower()[:1]
    return "+".join(mods + [key])


def _MAC_FKEY(k):
    return "<" + k.lower() + ">"


def check_update():
    """Есть ли новее релиз на GitHub. Возвращает {version, url, asset} или None."""
    import requests
    try:
        r = requests.get(
            f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest",
            timeout=10, headers={"Accept": "application/vnd.github+json"})
    except Exception as e:
        log.info("проверка обновлений не удалась: %s", e)
        return None
    if r.status_code != 200:
        return None
    data = r.json()
    latest = data.get("tag_name", "")
    if _ver_tuple(latest) <= _ver_tuple(APP_VERSION):
        return None
    asset = None
    for a in data.get("assets", []):
        name = a.get("name", "").lower()
        if name.endswith(".exe") or name.endswith(".zip"):
            asset = a.get("browser_download_url")
            break
    return {"version": latest, "url": data.get("html_url") or RELEASES_URL,
            "asset": asset}


def setup_logging(debug=False):
    """Файловый лог рядом с конфигом: translator.log (ротация 500 КБ x2)."""
    path = DATA_DIR / "translator.log"
    handler = logging.handlers.RotatingFileHandler(
        path, maxBytes=500_000, backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname).1s %(message)s", datefmt="%H:%M:%S"))
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(logging.DEBUG if debug else logging.INFO)
    log.info("=== запуск, debug=%s ===", debug)

IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform == "win32"

# APP_DIR — где лежит исполняемый файл (рядом файлы аддона). DATA_DIR — куда
# пишем конфиг и логи: рядом для portable; в системной папке пользователя при
# установке в Program Files (Win) или .app-бандл (Mac), где нет прав на запись.
if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).parent
    if IS_MAC:
        # внутри .app писать нельзя -> ~/Library/Application Support/Audarma
        DATA_DIR = Path.home() / "Library" / "Application Support" / "Audarma"
    else:
        _pf = os.environ.get("ProgramFiles", ""), os.environ.get(
            "ProgramFiles(x86)", "")
        _in_pf = any(p and str(APP_DIR).lower().startswith(p.lower())
                     for p in _pf)
        DATA_DIR = (Path(os.environ.get("LOCALAPPDATA") or APP_DIR) / "Audarma"
                    if _in_pf else APP_DIR)
else:
    APP_DIR = DATA_DIR = Path(__file__).parent
try:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    DATA_DIR = APP_DIR
CONFIG_PATH = DATA_DIR / "config.json"
# миграция portable-конфига рядом с exe -> в DATA_DIR при первом запуске
if DATA_DIR != APP_DIR and not CONFIG_PATH.exists() \
        and (APP_DIR / "config.json").exists():
    try:
        import shutil as _sh
        _sh.copy(APP_DIR / "config.json", CONFIG_PATH)
    except OSError:
        pass

DEFAULT_CONFIG = {
    "source": "ocr",           # "ocr" (снимки экрана) или "log" (WoWChatLog.txt)
    "chat_log": None,          # путь к Logs\WoWChatLog.txt (включается /chatlog)
    "window_title": None,      # заголовок окна игры; None = захват экрана
    "region": None,            # [l, t, r, b]: в координатах клиентской области
                               # окна (если window_title задан) или экрана
    "poll_interval": 2.0,      # секунд между снимками
    "ocr_lang": "en-US",
    "incoming_target": "ru",   # чат переводим на этот язык
    "outgoing_target": "en",   # свой ввод переводим на этот
    "translator": "google",    # "google", "deepl" или "gemini"
    "deepl_api_key": "",       # ключ с deepl.com/pro-api (для translator=deepl)
    "deepl_endpoint": None,    # хост API, определяется кнопкой «Проверить»
    "gemini_api_key": "",      # (legacy) первый ключ — для совместимости
    "gemini_api_keys": [],     # пул ключей: при лимите одного берём следующий
    "gemini_model": None,      # None = gemini-flash-lite-latest
    "opacity": 0.92,
    "upscale": 2,              # OCR заметно лучше читает мелкий шрифт после увеличения
    "font_size": 11,
    "show_original": True,     # показывать ли оригинал над переводом
    "borderless": True,        # окно без системного заголовка
    "russian_whisper": True,   # русский шёпот показывать без перевода
    "auto_translate": True,    # False: показывать оригинал, перевод по клику
    "tabs": None,              # вкладки: [{name, types:[...], channels:[...]}]
    "bridge_hint": None,       # [x, y, cell, cols, rows] из команды /cbpos
    "ghost": 0,                # капля: 0 полный фон, 1 полупрозрачный, 2 прозрачный
    "font_family": "Segoe UI",
    "chat_styles": {},         # {тип: {bold, italic}} — начертание по типу
    "highlights": [],          # [{words: [...], color: "#ffd54a"}]
    "mutes": [],               # [{words: [...], on: True}] — скрывать сообщения
    "mutes_enabled": True,     # общий выключатель фильтра (кнопка-воронка)
    "autohide_bar": True,      # прятать верхние кнопки, пока мышь не на окне
    "clipboard_hotkey": True,  # включён ли глобальный хоткей «перевести буфер»
    "hotkey": None,            # {ctrl,alt,shift,meta,key} — сочетание клавиш
    "idle_hide": False,        # гасить чат через минуту без новых сообщений
    "wizard_done": False,      # мастер настройки пройден
    "skip_update_version": "", # версия обновления, которую пропустили
    "pinned": False,           # булавка: прятаться, когда игра не активна
}

# Данжи/рейды и их аббревиатуры для фильтра (правятся в панели «горы»)
DUNGEONS_DEFAULT = {
    # TBC данжи
    "Hellfire Ramparts": ["ramparts", "ramps", "рампы"],
    "The Blood Furnace": ["blood furnace", "furnace", "горнило"],
    "The Shattered Halls": ["shattered halls", "shh", "шх"],
    "Mana-Tombs": ["mana tombs", "гробницы маны"],
    "Auchenai Crypts": ["crypts", "auchenai", "крипты"],
    "Sethekk Halls": ["sethekk", "сетек"],
    "Shadow Labyrinth": ["shadow lab", "slabs", "sl", "лаба"],
    "The Slave Pens": ["slave pens", "sp", "загоны"],
    "The Underbog": ["underbog", "ub"],
    "The Steamvault": ["steamvault", "steam vault", "sv", "паровое"],
    "Old Hillsbrad Foothills": ["old hillsbrad", "ohb", "ohf", "охф"],
    "The Black Morass": ["black morass", "morass", "bm", "морасс"],
    "The Arcatraz": ["arcatraz", "arc", "арка"],
    "The Botanica": ["botanica", "bot", "ботаника"],
    "The Mechanar": ["mechanar", "mech", "меха"],
    "Magisters' Terrace": ["magisters", "mgt", "mrt", "терраса", "мгт"],
    # TBC рейды
    "Karazhan": ["karazhan", "kara", "кара", "каражан"],
    "Zul'Aman": ["zul'aman", "zulaman", "za", "за", "зуламан"],
    "Gruul's Lair": ["gruul", "груул"],
    "Magtheridon's Lair": ["magtheridon", "magth", "маг"],
    "Serpentshrine Cavern": ["ssc", "serpentshrine", "ссц"],
    "Tempest Keep": ["tempest keep", "tk", "the eye", "тк", "око"],
    "Hyjal Summit": ["hyjal", "mh", "хиджал"],
    "Black Temple": ["black temple", "bt", "бт"],
    "Sunwell Plateau": ["sunwell", "swp", "санвелл", "свп"],
    # Classic данжи
    "Ragefire Chasm": ["rfc", "ragefire"],
    "Wailing Caverns": ["wc", "wailing"],
    "The Deadmines": ["deadmines", "vc", "копи"],
    "Shadowfang Keep": ["sfk", "shadowfang"],
    "Blackfathom Deeps": ["bfd", "blackfathom"],
    "The Stockade": ["stockade", "stocks"],
    "Gnomeregan": ["gnomer", "gnomeregan"],
    "Razorfen Kraul": ["rfk", "kraul"],
    "Scarlet Monastery": ["sm", "scarlet", "graveyard", "library", "armory",
                          "cathedral", "cath", "монастырь"],
    "Razorfen Downs": ["rfd"],
    "Uldaman": ["uldaman", "uld", "ульда"],
    "Zul'Farrak": ["zf", "zul'farrak", "зф"],
    "Maraudon": ["maraudon", "mara", "мародон"],
    "Temple of Atal'Hakkar": ["sunken temple", "atal", "st"],
    "Blackrock Depths": ["brd", "depths"],
    "Lower Blackrock Spire": ["lbrs"],
    "Upper Blackrock Spire": ["ubrs"],
    "Dire Maul": ["dire maul", "dme", "dmw", "dmn", "dm east", "dm west",
                  "dm north", "дм"],
    "Scholomance": ["scholo", "школа"],
    "Stratholme": ["strat", "страт"],
    # Classic рейды
    "Molten Core": ["mc", "molten core", "мс"],
    "Onyxia's Lair": ["onyxia", "ony", "они"],
    "Blackwing Lair": ["bwl", "blackwing", "бвл"],
    "Zul'Gurub": ["zg", "zul'gurub", "зг"],
    "Ruins of Ahn'Qiraj": ["aq20", "ruins", "ак20"],
    "Ahn'Qiraj Temple": ["aq40", "aq", "ак40"],
    "Naxxramas": ["naxx", "накс"],
    "World Bosses": ["world boss", "kazzak", "azuregos", "doom lord",
                     "каззак", "азурегос"],
}

DUNGEON_GROUPS = [
    ("TBC — данжи", [
        "Hellfire Ramparts", "The Blood Furnace", "The Shattered Halls",
        "Mana-Tombs", "Auchenai Crypts", "Sethekk Halls", "Shadow Labyrinth",
        "The Slave Pens", "The Underbog", "The Steamvault",
        "Old Hillsbrad Foothills", "The Black Morass", "The Arcatraz",
        "The Botanica", "The Mechanar", "Magisters' Terrace",
    ]),
    ("TBC — рейды", [
        "Karazhan", "Zul'Aman", "Gruul's Lair", "Magtheridon's Lair",
        "Serpentshrine Cavern", "Tempest Keep", "Hyjal Summit",
        "Black Temple", "Sunwell Plateau",
    ]),
    ("Classic — данжи", [
        "Ragefire Chasm", "Wailing Caverns", "The Deadmines",
        "Shadowfang Keep", "Blackfathom Deeps", "The Stockade", "Gnomeregan",
        "Razorfen Kraul", "Scarlet Monastery", "Razorfen Downs", "Uldaman",
        "Zul'Farrak", "Maraudon", "Temple of Atal'Hakkar", "Blackrock Depths",
        "Lower Blackrock Spire", "Upper Blackrock Spire", "Dire Maul",
        "Scholomance", "Stratholme",
    ]),
    ("Classic — рейды", [
        "Molten Core", "Onyxia's Lair", "Blackwing Lair", "Zul'Gurub",
        "Ruins of Ahn'Qiraj", "Ahn'Qiraj Temple", "Naxxramas", "World Bosses",
    ]),
]

# имена из старой (короткой) версии каталога — вычищаются при миграции
DUNGEONS_LEGACY = {
    "Karazhan", "Gruul", "Magtheridon", "SSC", "TK / The Eye", "Zul'Aman",
    "Hyjal", "Black Temple", "Sunwell", "Ramparts", "Blood Furnace",
    "Shattered Halls", "Slave Pens", "Underbog", "Steamvault", "Mana-Tombs",
    "Auchenai Crypts", "Sethekk Halls", "Shadow Labyrinth", "Mechanar",
    "Botanica", "Arcatraz", "Old Hillsbrad", "Black Morass",
    "Magisters' Terrace",
}

# Типы каналов: (ключ, подпись в настройках); порядок = порядок в панели
CHANNEL_TYPES = [
    ("say", "Сказал"),
    ("yell", "Крик"),
    ("guild", "Гильдия"),
    ("officer", "Офицерский"),
    ("party", "Группа"),
    ("raid", "Рейд"),
    ("raid_warning", "Рейд-объявление"),
    ("whisper", "Шёпот"),
    ("channel", "Каналы (Общий, Торговля…)"),
    ("emote", "Эмоции"),
    ("system", "Системные и прочее"),
]

# Стандартные цвета чата WoW; можно переопределить в config.json -> chat_colors
CHAT_COLORS = {
    "say": "#ffffff",
    "yell": "#ff4040",
    "guild": "#40ff40",
    "officer": "#40c040",
    "party": "#aaaaff",
    "raid": "#ff7f00",
    "raid_warning": "#ff4810",
    "whisper": "#ff80ff",
    "channel": "#ffc0c0",
    "emote": "#ff8040",
    "system": "#ffff00",
}


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    try:
        cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    cfg["chat_colors"] = {**CHAT_COLORS, **cfg.get("chat_colors", {})}
    saved = cfg.get("channels") or {}
    cfg["channels"] = {key: bool(saved.get(key, True)) for key, _ in CHANNEL_TYPES}
    cfg["custom_channels"] = dict(cfg.get("custom_channels") or {})
    cfg["hotkey"] = normalize_hotkey(cfg.get("hotkey"))
    styles = cfg.get("chat_styles") if isinstance(cfg.get("chat_styles"), dict) else {}
    cfg["chat_styles"] = {
        k: {"bold": bool(v.get("bold")), "italic": bool(v.get("italic"))}
        for k, v in styles.items() if isinstance(v, dict)
    }
    hls = []
    for h in cfg.get("highlights") or []:
        if isinstance(h, dict) and h.get("words"):
            hls.append({
                "words": [str(w).strip() for w in h["words"] if str(w).strip()],
                "color": str(h.get("color") or "#ffd54a"),
            })
    cfg["highlights"] = hls
    # миграция одиночного ключа Gemini в пул
    keys = [str(k).strip() for k in (cfg.get("gemini_api_keys") or [])
            if str(k).strip()]
    legacy = str(cfg.get("gemini_api_key") or "").strip()
    if legacy and legacy not in keys:
        keys.insert(0, legacy)
    cfg["gemini_api_keys"] = keys
    cfg["gemini_api_key"] = keys[0] if keys else ""
    mutes = []
    for m in cfg.get("mutes") or []:
        if isinstance(m, dict) and m.get("words"):
            mutes.append({
                "words": [str(w).strip() for w in m["words"] if str(w).strip()],
                "on": bool(m.get("on", True)),
            })
    cfg["mutes"] = mutes
    all_types = [key for key, _ in CHANNEL_TYPES]
    tabs = []
    for t in cfg.get("tabs") or []:
        if isinstance(t, dict) and t.get("name"):
            tabs.append({
                "name": str(t["name"]),
                "types": [x for x in t.get("types", []) if x in all_types],
                "channels": [str(x) for x in t.get("channels", [])],
                "translator": t.get("translator")
                if t.get("translator") in ("google", "deepl", "gemini") else None,
            })
    if not tabs:
        # общий чат по умолчанию на Google — не тратит лимит Gemini на весь поток
        tabs = [{"name": "Все", "types": list(all_types), "channels": [],
                 "translator": "google"}]
    cfg["tabs"] = tabs
    # миграция старого bool-режима капли в трёхпозиционный
    cfg["ghost"] = 2 if cfg.get("ghost") is True else int(cfg.get("ghost") or 0) % 3
    saved_dg = cfg.get("dungeons") if isinstance(cfg.get("dungeons"), dict) else {}
    merged = dict(DUNGEONS_DEFAULT)
    for name, abbrs in saved_dg.items():
        if name in DUNGEONS_LEGACY and name not in DUNGEONS_DEFAULT:
            continue  # старое имя из прошлой версии каталога
        if isinstance(abbrs, list):
            merged[name] = [str(a) for a in abbrs]
    cfg["dungeons"] = merged
    cfg["dungeon_filter"] = [
        n for n in (cfg.get("dungeon_filter") or []) if n in cfg["dungeons"]
    ]
    return cfg


def tab_matches(tab, meta):
    """Попадает ли сообщение (meta от воркера) в эту вкладку."""
    if not meta:
        return True  # служебные сообщения — во все вкладки
    mtype, chan = meta.get("mtype"), meta.get("chan", "")
    if mtype == "channel":
        return "channel" in tab["types"] or chan in tab.get("channels", [])
    return mtype in tab["types"]


# "[2. Торговля - Город]" / "[4. Layer]" -> имя канала из префикса (OCR/лог)
CHANNEL_NAME_RE = re.compile(r"[\[\(|]\s*\d+\s*[.,]\s*([^\]\)|]{2,32})")


def channel_key(name, idx=""):
    """Ключ канала для настроек: базовое имя без зоны ("Trade - City" -> "Trade")."""
    name = (name or "").split(" - ")[0].strip()
    if name:
        return name
    return f"Канал {idx}" if idx else ""


_mute_key = None
_mute_re = None


def mute_match(cfg, text):
    """True, если текст попадает под фильтр «не показывать» (точное слово)."""
    global _mute_key, _mute_re
    if not cfg.get("mutes_enabled", True):
        return False
    rules = tuple(
        tuple(r["words"]) for r in cfg.get("mutes") or []
        if r.get("on", True) and r.get("words")
    )
    if rules != _mute_key:
        words = [re.escape(w.lower()) for ws in rules for w in ws if w]
        _mute_re = re.compile(
            r"(?<![a-zа-яё0-9])(?:" + "|".join(words) + r")(?![a-zа-яё0-9])",
            re.IGNORECASE,
        ) if words else None
        _mute_key = rules
    if _mute_re and _mute_re.search(text):
        log.debug("mute: скрыто «%s»", text[:80])
        return True
    return False


def channel_allowed(cfg, key):
    """Разрешён ли нумерованный канал. Новые каналы регистрируются на лету
    (появляются в панели «Каналы») и по умолчанию включены."""
    if not cfg["channels"].get("channel", True):
        return False
    if not key:
        return True
    known = cfg.setdefault("custom_channels", {})
    if key not in known:
        known[key] = True
        save_config(cfg)
    return known[key]


def save_config(cfg):
    try:
        CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    except OSError:
        pass


# ---------- провайдеры перевода ----------

class GoogleProvider:
    """Google Translate через deep-translator: бесплатно, без ключа."""

    def __init__(self, target):
        from deep_translator import GoogleTranslator

        self._t = GoogleTranslator(source="auto", target=target)

    def translate(self, text):
        return self._t.translate(text)


class DeepLProvider:
    """DeepL API. Ключ — в заголовке Authorization (auth_key устарел и на
    новых ключах не работает). Язык источника — авто."""

    TARGETS = {"en": "EN-US", "ru": "RU", "pt": "PT-BR", "zh": "ZH"}

    def __init__(self, target, api_key, host=None):
        self.key = api_key.strip()
        self.target = self.TARGETS.get(target.lower(), target.upper())
        host = host or deepl_host(self.key)
        self.url = f"https://{host}/v2/translate"

    def translate(self, text):
        import requests

        r = requests.post(
            self.url,
            headers={"Authorization": f"DeepL-Auth-Key {self.key}"},
            data={"text": text, "target_lang": self.target},
            timeout=10,
        )
        if r.status_code in (401, 403):
            raise RuntimeError("DeepL: ключ не принят (проверь в настройках)")
        if r.status_code == 456:
            raise RuntimeError("DeepL: месячная квота исчерпана")
        r.raise_for_status()
        return r.json()["translations"][0]["text"]


def deepl_host(key):
    return "api-free.deepl.com" if key.strip().endswith(":fx") else "api.deepl.com"


def deepl_check_key(key):
    """Проверка ключа через /v2/usage на обоих эндпоинтах.
    Возвращает (ok, host, message)."""
    import requests

    key = key.strip()
    hosts = ["api-free.deepl.com", "api.deepl.com"]
    if not key.endswith(":fx"):
        hosts.reverse()
    message = "ключ не принят"
    for host in hosts:
        try:
            r = requests.get(
                f"https://{host}/v2/usage",
                headers={"Authorization": f"DeepL-Auth-Key {key}"},
                timeout=10,
            )
        except Exception as e:
            message = f"сеть недоступна: {e}"
            continue
        if r.status_code == 200:
            u = r.json()
            used = u.get("character_count", 0)
            limit = u.get("character_limit", 0)
            return True, host, f"ключ рабочий: {used:,} из {limit:,} знаков".replace(",", " ")
        if r.status_code in (401, 403):
            message = "ключ не принят"
        else:
            message = f"DeepL ответил HTTP {r.status_code}"
    return False, None, message


GEMINI_PROMPT = (
    "Ты переводчик игрового чата World of Warcraft (Classic/TBC). Переведи "
    "сообщение игрока на {lang}: разговорно, кратко, как пишут игроки, без "
    "канцелярита. Понимай специфику: LF/LF2M — поиск людей в группу, "
    "WTS/WTB — продажа/покупка, pst/w — «пишите в лс», hc — героик, "
    "summ — призыв, res — воскрешение, pull — начало боя. "
    "Рейдовые анонсы: GM или G+M — рейд Груул + Магтеридон, KZ/kara — "
    "Каражан, DST — Dragonspine Trophy (тринкет с Груула, название не "
    "переводить). Лут-правила: HR — хард-резерв (предмет закреплён и не "
    "разыгрывается), SR — софт-резерв (резервируешь предмет, ролл среди "
    "зарезервировавших), MS>OS / ms os — приоритет мейн-спека над "
    "офф-спеком, GDKP — лут через аукцион за голд, BiS — лучший предмет в "
    "слот, need/greed — нужда/жадность, attuned/atn — есть доступ в рейд. "
    "При переводе НА РУССКИЙ разворачивай эти сокращения в понятные слова, "
    "НЕ транслитерируй их: «GM DST HR SR MS OS» → «Груул + Магтеридон, DST "
    "в хард-резерве, остальное софт-резерв, мейн-спек > офф-спек». "
    "На английский — наоборот, используй сами сокращения (HR, SR, MS>OS). "
    "НЕ переводи: ники игроков, названия подземелий и рейдов (Karazhan, SSC, "
    "Gruul, Слейв Пенс...), серверные термины и метки вида {{rt8}} или "
    "{{skull}} — оставляй их как есть. Всё, что в квадратных скобках — "
    "[Thunderfury], [Slave Pens], [квест] — это игровые ссылки на предметы, "
    "квесты и локации: копируй их в ответ ДОСЛОВНО, символ в символ, вместе "
    "со скобками. "
    "При переводе НА АНГЛИЙСКИЙ активно используй принятые в игре "
    "сокращения, где уместно: gj, gz, gl hf, ty, np, wp, brb, afk, omw, "
    "inc, rdy, lf, lfg, pst. При переводе НА РУССКИЙ такие сокращения "
    "передавай коротко по смыслу (gz — «грац», gl hf — «удачи», wp — "
    "«хорошо сыграли»). Ответь ТОЛЬКО переводом, без кавычек и пояснений."
)


def language_catalog():
    """{код: английское название} — каталог языков Google Translate."""
    try:
        from deep_translator.constants import GOOGLE_LANGUAGES_TO_CODES
        return {v: k for k, v in GOOGLE_LANGUAGES_TO_CODES.items()}
    except Exception:
        return {"ru": "russian", "en": "english", "de": "german",
                "fr": "french", "es": "spanish"}


_gemini_key_cd = {}  # ключ -> до какого времени на кулдауне (после 429)


class GeminiProvider:
    """Google Gemini: нейроперевод с WoW-промптом. Пул ключей: при лимите
    одного берётся следующий; исчерпаны все — ошибка (снаружи фолбэк)."""

    LANGS = {"ru": "русский", "en": "английский"}

    def __init__(self, target, api_keys, model=None):
        if isinstance(api_keys, str):
            api_keys = [api_keys]
        self.keys = [k.strip() for k in api_keys if k and k.strip()]
        self.model = (model or "gemini-flash-lite-latest").strip()
        lang = (self.LANGS.get(target.lower())
                or language_catalog().get(target.lower(), target))
        self.prompt = GEMINI_PROMPT.format(lang=lang)
        self.url = ("https://generativelanguage.googleapis.com/v1beta/models/"
                    f"{self.model}:generateContent")

    def _request(self, key, text):
        import requests

        r = requests.post(
            self.url,
            headers={"x-goog-api-key": key,
                     "Content-Type": "application/json"},
            json={
                "system_instruction": {"parts": [{"text": self.prompt}]},
                "contents": [{"parts": [{"text": text}]}],
                "generationConfig": {"temperature": 0.2,
                                     "maxOutputTokens": 500},
            },
            timeout=15,
        )
        gemini_note_call(r.status_code == 200)
        return r

    def translate(self, text):
        if not self.keys:
            raise RuntimeError("Gemini: ключи не заданы")
        now = time.time()
        last_error = None
        for i, key in enumerate(self.keys):
            if _gemini_key_cd.get(key, 0) > now:
                continue
            r = self._request(key, text)
            if r.status_code == 429:
                _gemini_key_cd[key] = now + 60
                last_error = "Gemini: лимит запросов"
                log.info("gemini: ключ #%d в лимите, пробую следующий", i + 1)
                continue
            if r.status_code in (400, 401, 403):
                last_error = f"Gemini: ключ #{i + 1} не принят"
                log.warning(last_error)
                continue
            r.raise_for_status()
            data = r.json()
            try:
                return data["candidates"][0]["content"]["parts"][0][
                    "text"].strip()
            except (KeyError, IndexError):
                raise RuntimeError("Gemini: пустой ответ (сработал фильтр?)")
        raise RuntimeError(
            (last_error or "Gemini: все ключи на кулдауне") + " (все ключи)")


# ---- учёт лимитов Gemini (фри-тир: ~15 запросов/мин, ~1500/день по PT) ----

_gemini_calls = deque(maxlen=300)
_gemini_day = {"date": None, "count": 0}


def _pt_today():
    # сутки квоты Google — по тихоокеанскому времени (летом UTC-7)
    return time.strftime("%Y-%m-%d", time.gmtime(time.time() - 7 * 3600))


def gemini_note_call(ok):
    _gemini_calls.append(time.time())
    d = _pt_today()
    if _gemini_day["date"] != d:
        _gemini_day["date"], _gemini_day["count"] = d, 0
    if ok:
        _gemini_day["count"] += 1


def gemini_stats():
    """(запросов за минуту, за день, секунд кулдауна)."""
    now = time.time()
    d = _pt_today()
    if _gemini_day["date"] != d:
        _gemini_day["date"], _gemini_day["count"] = d, 0
    rpm = sum(1 for t in _gemini_calls if now - t < 60)
    cooldown = max(0.0, _provider_cooldown.get("gemini", 0) - now)
    return rpm, _gemini_day["count"], cooldown


def gemini_restore_usage(cfg):
    u = cfg.get("gemini_usage") or {}
    if u.get("date") == _pt_today():
        _gemini_day["date"] = u["date"]
        _gemini_day["count"] = int(u.get("count", 0))


def gemini_store_usage(cfg):
    cfg["gemini_usage"] = dict(_gemini_day)


def gemini_check_key(key):
    """Проверка ключа Gemini списком моделей. Возвращает (ok, message)."""
    import requests

    try:
        r = requests.get(
            "https://generativelanguage.googleapis.com/v1beta/models",
            headers={"x-goog-api-key": key.strip()},
            timeout=10,
        )
    except Exception as e:
        return False, f"сеть недоступна: {e}"
    if r.status_code == 200:
        n = len(r.json().get("models", []))
        return True, f"ключ рабочий, доступно моделей: {n}"
    if r.status_code in (400, 401, 403):
        return False, "ключ не принят"
    return False, f"Gemini ответил HTTP {r.status_code}"


_translator_cache = {}


def effective_provider(cfg, name):
    """Каноничный провайдер: None -> глобальный; без ключа -> google."""
    name = name or cfg.get("translator", "google")
    if name == "deepl" and not cfg.get("deepl_api_key", "").strip():
        return "google"
    if name == "gemini" and not (cfg.get("gemini_api_keys")
                                 or cfg.get("gemini_api_key", "").strip()):
        return "google"
    return name


def translator_for(cfg, prov, target):
    key = (prov, target)
    t = _translator_cache.get(key)
    if t is None:
        if prov == "deepl":
            t = DeepLProvider(target, cfg["deepl_api_key"],
                              host=cfg.get("deepl_endpoint"))
        elif prov == "gemini":
            keys = cfg.get("gemini_api_keys") or [cfg.get("gemini_api_key", "")]
            t = GeminiProvider(target, keys, model=cfg.get("gemini_model"))
        else:
            t = GoogleProvider(target)
        _translator_cache[key] = t
    return t


def reset_translator_cache():
    _translator_cache.clear()


def make_translator(cfg, target):
    """Провайдер по глобальным настройкам (для исходящих сообщений)."""
    return translator_for(cfg, effective_provider(cfg, None), target)


def translate_text(cfg, text):
    """Перевод произвольного текста (для буфера обмена). Направление —
    по языку: кириллица -> outgoing, иначе -> incoming. Возвращает
    (перевод, целевой_код) или (None, None), если переводить нечего."""
    text = (text or "").strip()
    if len(NORM_RE.sub("", text)) < 2:
        return None, None
    target = cfg["outgoing_target"] if mostly_cyrillic(text) else cfg["incoming_target"]
    prov = effective_provider(cfg, None)
    try:
        res = safe_translate(translator_for(cfg, prov, target), text)
    except Exception:
        res = safe_translate(translator_for(cfg, "google", target), text)
    return (res, target) if res else (None, None)


# Игровые ссылки [Предмет]/[Квест]: прячем от переводчика плейсхолдерами
# и возвращаем дословно — работает с любым провайдером.
BRACKET_LINK_RE = re.compile(r"\[[^\[\]\n]{1,80}\]")
PLACEHOLDER_RE = re.compile(r"[⟦\[]\s*(\d+)\s*[⟧\]]")


def protect_links(text):
    links = []

    def sub(m):
        links.append(m.group(0))
        return f"⟦{len(links) - 1}⟧"

    return BRACKET_LINK_RE.sub(sub, text), links


def restore_links(text, links):
    if not links:
        return text

    def sub(m):
        i = int(m.group(1))
        return links[i] if i < len(links) else m.group(0)

    return PLACEHOLDER_RE.sub(sub, text)


def safe_translate(translator, text):
    """Перевод с сохранением [игровых ссылок] дословно."""
    prot, links = protect_links(text)
    res = translator.translate(prot)
    return restore_links(res, links) if res else res


_provider_cooldown = {}


def translate_for_tabs(cfg, meta, body, notify):
    """Переводит body всеми провайдерами вкладок, куда попадает сообщение.
    Возвращает ({провайдер: перевод}, {провайдер: кто реально переводил});
    совпавшие с оригиналом отбрасываются. При сбое провайдера — тихий
    фолбэк на Google и 30-секундный кулдаун."""
    provs = {
        effective_provider(cfg, t.get("translator"))
        for t in cfg.get("tabs", []) if tab_matches(t, meta)
    }
    if not provs:
        provs = {effective_provider(cfg, None)}
    out, used = {}, {}
    for prov in provs:
        res = None
        real = prov
        if prov != "google" and time.time() < _provider_cooldown.get(prov, 0):
            real = "google"  # провайдер на кулдауне после сбоя
        try:
            res = safe_translate(
                translator_for(cfg, real, cfg["incoming_target"]), body)
        except Exception as e:
            log.warning("перевод (%s) не удался: %s", real, e)
            if real != "google":
                _provider_cooldown[prov] = time.time() + 30
                notify(f"{real}: {e} — временно перевожу через Google")
                try:
                    res = safe_translate(
                        translator_for(cfg, "google", cfg["incoming_target"]),
                        body)
                    real = "google"
                except Exception as e2:
                    log.warning("фолбэк google тоже упал: %s", e2)
                    notify(f"перевод недоступен: {e2}")
                    continue
            else:
                notify(f"перевод недоступен: {e}")
                continue
        if res and normalize_line(res) != normalize_line(body):
            out[prov] = res
            used[prov] = real
    return out, used


def addon_source_dir():
    """Папка с файлами аддона Audarma (рядом с exe или в проекте)."""
    from pathlib import Path
    for base in (APP_DIR, Path.cwd(), Path(__file__).parent):
        d = base / "Audarma"
        if (d / "Audarma.lua").exists():
            return d
    return None


def find_addon_targets(root):
    """Папки Interface\\AddOns под выбранным каталогом WoW."""
    from pathlib import Path
    root = Path(root)
    targets = []
    if root.name.lower() == "addons":
        targets.append(root)
    p = root / "Interface" / "AddOns"
    if p.is_dir():
        targets.append(p)
    try:
        for sub in root.glob("*/Interface/AddOns"):
            if sub.is_dir():
                targets.append(sub)
    except OSError:
        pass
    # уникальные, сохраняя порядок
    seen, out = set(), []
    for t in targets:
        key = str(t).lower()
        if key not in seen:
            seen.add(key)
            out.append(t)
    return out


def install_addon(target_addons):
    """Скопировать Audarma в папку AddOns. Возвращает путь назначения."""
    import shutil
    from pathlib import Path
    src = addon_source_dir()
    if not src:
        raise RuntimeError("файлы аддона Audarma не найдены рядом с программой")
    dst = Path(target_addons) / "Audarma"
    dst.mkdir(parents=True, exist_ok=True)
    for name in ("Audarma.lua", "Audarma.toc", "Bindings.xml"):
        if (src / name).exists():
            shutil.copy(src / name, dst / name)
    return dst


def virtual_screen():
    """(x, y, w, h) виртуального экрана (все мониторы)."""
    if not IS_WIN:
        return 0, 0, 100000, 100000  # на Mac координаты абсолютные
    gm = ctypes.windll.user32.GetSystemMetrics
    return gm(76), gm(77), gm(78), gm(79)


# ---------- захват окна (PrintWindow), а не экрана ----------

if IS_WIN:
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    user32.WindowFromPoint.argtypes = [wintypes.POINT]
    user32.WindowFromPoint.restype = wintypes.HWND
else:
    user32 = gdi32 = None  # на macOS — через wow_translator_mac


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32),
        ("biHeight", ctypes.c_int32), ("biPlanes", ctypes.c_uint16),
        ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
        ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_int32),
        ("biYPelsPerMeter", ctypes.c_int32), ("biClrUsed", ctypes.c_uint32),
        ("biClrImportant", ctypes.c_uint32),
    ]


def get_window_title(hwnd):
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def window_process_exe(hwnd):
    """Имя exe процесса окна (в нижнем регистре) или ''."""
    k32 = ctypes.windll.kernel32
    pid = ctypes.c_ulong()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    h = k32.OpenProcess(0x1000, False, pid.value)  # QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(260)
        size = ctypes.c_ulong(260)
        if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value).lower()
        return ""
    finally:
        k32.CloseHandle(h)


def find_window_by_title(title):
    """Окно игры по заголовку. Приоритет: точное совпадение заголовка,
    затем процесс wow*.exe — чтобы не прицепиться к вкладке браузера,
    в названии которой тоже есть «World of Warcraft»."""
    matches = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            t = get_window_title(hwnd)
            if t and title.lower() in t.lower():
                matches.append((hwnd, t))
        return True

    user32.EnumWindows(cb, 0)
    if not matches:
        return None
    for hwnd, t in matches:
        if t.strip().lower() == title.strip().lower():
            return hwnd
    for hwnd, _t in matches:
        if window_process_exe(hwnd).startswith("wow"):
            return hwnd
    return matches[0][0]


def find_game_window(title_hint=None):
    """Окно самой игры (процесс wow*.exe); title_hint — лишь подсказка."""
    for title in filter(None, [title_hint, "World of Warcraft"]):
        hwnd = find_window_by_title(title)
        if hwnd and window_process_exe(hwnd).startswith("wow"):
            return hwnd
    return None


def top_window_at(x, y):
    """Топ-уровневое окно в точке экрана; (None, '') если это рабочий стол."""
    hwnd = user32.WindowFromPoint(wintypes.POINT(x, y))
    if not hwnd:
        return None, ""
    root = user32.GetAncestor(hwnd, 2)  # GA_ROOT
    cls = ctypes.create_unicode_buffer(64)
    user32.GetClassNameW(root, cls, 64)
    if cls.value in ("Progman", "WorkerW"):
        return None, ""
    return root, get_window_title(root)


def tk_hwnd(root):
    """HWND настоящего top-level окна tkinter (winfo_id даёт внутреннее)."""
    return user32.GetParent(root.winfo_id())


def set_borderless(root, enabled, thickframe=True):
    """Убирает/возвращает системный заголовок; thickframe=False убирает и
    кромку ресайза (полностью без рамок — для режима капли)."""
    hwnd = tk_hwnd(root)
    GWL_STYLE, WS_CAPTION, WS_THICKFRAME = -16, 0x00C00000, 0x00040000
    style = user32.GetWindowLongW(hwnd, GWL_STYLE)
    if enabled:
        style &= ~WS_CAPTION
        if thickframe:
            style |= WS_THICKFRAME
        else:
            style &= ~WS_THICKFRAME
    else:
        style = style | WS_CAPTION | WS_THICKFRAME
    user32.SetWindowLongW(hwnd, GWL_STYLE, style)
    # SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_FRAMECHANGED
    user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0020)


def client_origin(hwnd):
    pt = wintypes.POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(pt))
    return pt.x, pt.y


def capture_client(hwnd):
    """Снимок клиентской области окна через PrintWindow (работает и когда окно
    перекрыто другими). None, если не получилось."""
    rect = wintypes.RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
        return None
    w, h = rect.right, rect.bottom
    if w <= 0 or h <= 0:
        return None

    hdc = user32.GetDC(hwnd)
    if not hdc:
        return None
    memdc = bmp = old = None
    try:
        memdc = gdi32.CreateCompatibleDC(hdc)
        bmp = gdi32.CreateCompatibleBitmap(hdc, w, h)
        old = gdi32.SelectObject(memdc, bmp)
        # PW_CLIENTONLY | PW_RENDERFULLCONTENT — иначе D3D-окна отдают черноту
        if not user32.PrintWindow(hwnd, memdc, 3):
            return None
        gdi32.SelectObject(memdc, old)
        old = None

        bmi = BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.biWidth, bmi.biHeight = w, -h  # top-down
        bmi.biPlanes, bmi.biBitCount, bmi.biCompression = 1, 32, 0
        buf = ctypes.create_string_buffer(w * h * 4)
        if not gdi32.GetDIBits(memdc, bmp, 0, h, buf, ctypes.byref(bmi), 0):
            return None
        img = Image.frombuffer("RGB", (w, h), buf, "raw", "BGRX", 0, 1)
        # полностью чёрный кадр = PrintWindow не смог отрисовать содержимое
        if img.convert("L").getextrema() == (0, 0):
            return None
        return img
    finally:
        if old:
            gdi32.SelectObject(memdc, old)
        if bmp:
            gdi32.DeleteObject(bmp)
        if memdc:
            gdi32.DeleteDC(memdc)
        user32.ReleaseDC(hwnd, hdc)


# ---------- платформенно-нейтральные обёртки над окном игры ----------
# hwnd на Windows, kCGWindowNumber на macOS — воркеры работают через них.

def _mac():
    import wow_translator_mac as m
    return m


def game_window(title_hint=None):
    return _mac().find_game_window(title_hint) if IS_MAC \
        else find_game_window(title_hint)


def window_is_game(handle):
    """Валиден ли handle и принадлежит ли окну игры."""
    if not handle:
        return False
    if IS_MAC:
        return _mac().window_exists(handle)
    return bool(user32.IsWindow(handle)
                and window_process_exe(handle).startswith("wow"))


def window_is_minimized(handle):
    return _mac().window_minimized(handle) if IS_MAC \
        else bool(user32.IsIconic(handle))


def window_is_frontmost(handle):
    """Игра (или сам оверлей) на переднем плане — для булавки."""
    if IS_MAC:
        return _mac().game_is_frontmost(handle)
    fg = user32.GetForegroundWindow()
    if fg == handle:
        return True
    pid = ctypes.c_ulong()
    user32.GetWindowThreadProcessId(fg, ctypes.byref(pid))
    return pid.value == os.getpid()


def capture_window(handle):
    return _mac().capture_window(handle) if IS_MAC else capture_client(handle)


def window_origin(handle):
    return _mac().client_origin(handle) if IS_MAC else client_origin(handle)


def grab_screen_region(l, t, r, b):
    """Снимок области экрана (для OCR)."""
    if IS_MAC:
        return _mac().screen_grab(l, t, r, b)
    vx, vy, _, _ = virtual_screen()
    return ImageGrab.grab(bbox=(l - vx, t - vy, r - vx, b - vy),
                          all_screens=True)


CYRILLIC_RE = re.compile(r"[а-яё]", re.IGNORECASE)
LATIN_RE = re.compile(r"[a-z]", re.IGNORECASE)
NORM_RE = re.compile(r"[^0-9a-zа-яё]+", re.IGNORECASE)
TIMESTAMP_RE = re.compile(r"^\[?\d{1,2}[:.]\d{2}(?:[:.]\d{2})?\]?\s*")
# Начало нового сообщения = строка с таймстампом. Лояльно к огрехам OCR:
# скобка может распознаться как ( или |, двоеточие — как точка или запятая.
MSG_START_RE = re.compile(
    r"^\s*[\[\(|]?\s*\d{1,2}\s*[:.,;]\s*\d{2}(?:\s*[:.,;]\s*\d{2})?\s*(?:[AP]M)?\s*[\]\)|]?",
    re.IGNORECASE,
)


def split_prefix(text):
    """('[20:15] [Guild] [Ник]:', 'текст') либо ('', весь текст).

    Префикс — всё до первого «двоеточие + пробел» в начале строки. Двоеточия
    таймстампов не мешают: за ними цифра, а не пробел. Такой разбор переживает
    OCR-огрехи вроде ']' распознанной как '1' или 'l'."""
    m = re.search(r"[:;](?=\s)", text[:90])
    if m:
        prefix, body = text[: m.start() + 1], text[m.start() + 1 :].strip()
        if len(body) >= 2:
            return prefix, body
    return "", text


def normalize_line(text):
    """Ключ для дедупликации: без таймстампа, пунктуации и регистра."""
    return NORM_RE.sub("", TIMESTAMP_RE.sub("", text).lower())


def draw_ui_icon(name, px):
    """Цветные иконки панели. Рисуем с 4-кратным запасом и сглаживаем."""
    S = px * 4
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    c = S / 2
    if name == "play":
        d.polygon([(S * 0.30, S * 0.15), (S * 0.88, c), (S * 0.30, S * 0.85)],
                  fill="#58c470")
    elif name == "pause":
        w = S * 0.18
        d.rounded_rectangle((S * 0.24, S * 0.15, S * 0.24 + w, S * 0.85),
                            radius=w / 3, fill="#5b9dd9")
        d.rounded_rectangle((S * 0.76 - w, S * 0.15, S * 0.76, S * 0.85),
                            radius=w / 3, fill="#5b9dd9")
    elif name == "search":  # лупа
        lw = max(4, int(S * 0.09))
        d.ellipse((S * 0.12, S * 0.12, S * 0.66, S * 0.66),
                  outline="#6fb3e8", width=lw, fill=(111, 179, 232, 50))
        d.line((S * 0.60, S * 0.60, S * 0.90, S * 0.90), fill="#6fb3e8",
               width=int(lw * 1.3))
    elif name == "mountain":  # данжи/рейды
        d.ellipse((S * 0.66, S * 0.04, S * 0.94, S * 0.32), fill="#f2c94c")
        d.polygon([(S * 0.02, S * 0.92), (S * 0.40, S * 0.16), (S * 0.74, S * 0.92)],
                  fill="#8593c9")
        d.polygon([(S * 0.40, S * 0.16), (S * 0.30, S * 0.38), (S * 0.36, S * 0.34),
                   (S * 0.42, S * 0.40), (S * 0.50, S * 0.36)], fill="#eef2fb")
        d.polygon([(S * 0.36, S * 0.92), (S * 0.68, S * 0.40), (S * 0.98, S * 0.92)],
                  fill="#57a06b")
        d.polygon([(S * 0.68, S * 0.40), (S * 0.60, S * 0.56), (S * 0.66, S * 0.52),
                   (S * 0.72, S * 0.58), (S * 0.78, S * 0.52)], fill="#eef2fb")
    elif name == "clear":  # корзина
        body = "#c9788a"
        d.polygon([(S * 0.24, S * 0.32), (S * 0.76, S * 0.32),
                   (S * 0.68, S * 0.88), (S * 0.32, S * 0.88)], fill=body)
        d.rounded_rectangle((S * 0.16, S * 0.18, S * 0.84, S * 0.28),
                            radius=S * 0.05, fill="#d98ea0")
        d.rounded_rectangle((S * 0.38, S * 0.08, S * 0.62, S * 0.18),
                            radius=S * 0.04, fill="#d98ea0")
        for x in (0.40, 0.50, 0.60):
            d.line((S * x, S * 0.40, S * x, S * 0.78), fill="#8f4d5d",
                   width=max(3, int(S * 0.045)))
    elif name == "gear":
        col = "#9fb0c9"
        r_out, r_teeth, r_hole = S * 0.30, S * 0.45, S * 0.13
        for i in range(8):
            a = i * math.pi / 4 + math.pi / 8
            d.line((c + math.cos(a) * r_out * 0.7, c + math.sin(a) * r_out * 0.7,
                    c + math.cos(a) * r_teeth, c + math.sin(a) * r_teeth),
                   fill=col, width=max(4, int(S * 0.15)))
        d.ellipse((c - r_out, c - r_out, c + r_out, c + r_out), fill=col)
        d.ellipse((c - r_hole, c - r_hole, c + r_hole, c + r_hole),
                  fill=(0, 0, 0, 0))
    elif name == "plug":  # штекер
        col, dark = "#e8b04d", "#c98f2e"
        d.rounded_rectangle((S * 0.29, S * 0.06, S * 0.40, S * 0.36),
                            radius=S * 0.04, fill=dark)
        d.rounded_rectangle((S * 0.60, S * 0.06, S * 0.71, S * 0.36),
                            radius=S * 0.04, fill=dark)
        d.rounded_rectangle((S * 0.18, S * 0.30, S * 0.82, S * 0.64),
                            radius=S * 0.10, fill=col)
        d.rectangle((S * 0.45, S * 0.64, S * 0.55, S * 0.92), fill=col)
    elif name == "scroll":  # автопрокрутка — стрелка вниз к линии
        col = "#7dc9d8"
        d.line((c, S * 0.12, c, S * 0.62), fill=col, width=max(4, int(S * 0.10)))
        d.polygon([(S * 0.30, S * 0.48), (S * 0.70, S * 0.48), (c, S * 0.74)],
                  fill=col)
        d.line((S * 0.22, S * 0.88, S * 0.78, S * 0.88), fill=col,
               width=max(4, int(S * 0.09)))
    elif name == "funnel":  # воронка — фильтр сообщений
        col = "#c9a15e"
        d.polygon([(S * 0.10, S * 0.10), (S * 0.90, S * 0.10),
                   (S * 0.60, S * 0.48), (S * 0.60, S * 0.86),
                   (S * 0.40, S * 0.74), (S * 0.40, S * 0.48)], fill=col)
        d.line((S * 0.10, S * 0.10, S * 0.90, S * 0.10), fill="#e0bd7e",
               width=max(3, int(S * 0.08)))
    elif name == "pin":  # булавка — сворачиваться вместе с игрой
        d.ellipse((S * 0.30, S * 0.06, S * 0.70, S * 0.30), fill="#e07070")
        d.rectangle((S * 0.42, S * 0.22, S * 0.58, S * 0.52), fill="#c95f5f")
        d.ellipse((S * 0.24, S * 0.46, S * 0.76, S * 0.62), fill="#e07070")
        d.polygon([(c, S * 0.96), (S * 0.45, S * 0.58), (S * 0.55, S * 0.58)],
                  fill="#c9c9d4")
    elif name == "drop":  # капля — режим прозрачности
        d.polygon([(c, S * 0.04), (S * 0.80, S * 0.55), (S * 0.20, S * 0.55)],
                  fill="#6fb3e8")
        d.ellipse((S * 0.18, S * 0.36, S * 0.82, S * 0.96), fill="#6fb3e8")
        d.ellipse((S * 0.54, S * 0.60, S * 0.70, S * 0.80), fill="#d7ebf9")
    elif name == "close":
        w = max(5, int(S * 0.14))
        d.line((S * 0.24, S * 0.24, S * 0.76, S * 0.76), fill="#d96a6a", width=w)
        d.line((S * 0.76, S * 0.24, S * 0.24, S * 0.76), fill="#d96a6a", width=w)
    return img.resize((px, px), Image.LANCZOS)


# ---------- метки цели ({skull}, {rt8}, {череп} ...) ----------

RT_ALIASES = {
    "rt1": 1, "star": 1, "звезда": 1,
    "rt2": 2, "circle": 2, "круг": 2, "кружок": 2,
    "rt3": 3, "diamond": 3, "ромб": 3,
    "rt4": 4, "triangle": 4, "треугольник": 4,
    "rt5": 5, "moon": 5, "полумесяц": 5, "месяц": 5, "луна": 5,
    "rt6": 6, "square": 6, "квадрат": 6,
    "rt7": 7, "cross": 7, "x": 7, "крест": 7,
    "rt8": 8, "skull": 8, "череп": 8,
}
RT_RE = re.compile(r"\{\s*([a-zA-Zа-яА-ЯёЁ0-9]{1,16})\s*\}")


def draw_rt_icon(n, px):
    """Значок метки цели n (1-8) размером px, в духе иконок WoW."""
    img = Image.new("RGBA", (px, px), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    m = px / 2
    if n == 1:  # звезда, жёлтая
        pts = []
        for i in range(10):
            r = m if i % 2 == 0 else m * 0.42
            a = -math.pi / 2 + i * math.pi / 5
            pts.append((m + r * math.cos(a), m + r * math.sin(a)))
        d.polygon(pts, fill="#fff243")
    elif n == 2:  # круг, оранжевый
        d.ellipse((1, 1, px - 2, px - 2), fill="#ff7f3f")
    elif n == 3:  # ромб, фиолетовый
        d.polygon([(m, 0), (px - 1, m), (m, px - 1), (0, m)], fill="#d75ff0")
    elif n == 4:  # треугольник, зелёный
        d.polygon([(m, 1), (px - 2, px - 2), (1, px - 2)], fill="#4fe44f")
    elif n == 5:  # полумесяц, серебристый
        d.ellipse((1, 1, px - 2, px - 2), fill="#c3d9e8")
        off = m * 0.62
        d.ellipse((1 + off, 1 - off, px - 2 + off, px - 2 - off), fill=(0, 0, 0, 0))
    elif n == 6:  # квадрат, синий
        d.rectangle((1, 1, px - 2, px - 2), fill="#40a6ff")
    elif n == 7:  # крест, красный
        w = max(2, px // 4)
        d.line((2, 2, px - 3, px - 3), fill="#ff4040", width=w)
        d.line((px - 3, 2, 2, px - 3), fill="#ff4040", width=w)
    else:  # череп, белый
        d.ellipse((1, 0, px - 2, int(px * 0.78)), fill="#f2f2f2")
        d.rectangle((m - m * 0.45, px * 0.55, m + m * 0.45, px - 1), fill="#f2f2f2")
        ew = max(2, px // 5)
        ey = px * 0.3
        d.ellipse((m - m * 0.62, ey, m - m * 0.62 + ew, ey + ew), fill="#16161c")
        d.ellipse((m + m * 0.62 - ew, ey, m + m * 0.62, ey + ew), fill="#16161c")
        d.polygon([(m, px * 0.5), (m - px * 0.08, px * 0.62), (m + px * 0.08, px * 0.62)],
                  fill="#16161c")
    return img


# Ник: скобочная группа, начинающаяся с буквы. Закрывающая скобка у OCR
# нередко превращается в 1/l/I — допускаем и их.
BRACKET_GROUP_RE = re.compile(
    r"[\[\(|]([A-Za-zА-Яа-яЁё][^\[\]\(\)|:;]{1,23}?)[\]\)|l1I](?=[\s:;,]|$)"
)
# Формат say/yell без скобок: "Thrall says:", "Тралл говорит:"
UNBRACKETED_NICK_RE = re.compile(
    r"^\s*([A-Za-zА-Яа-яЁё][\wА-Яа-яЁё'-]{1,23})\s+"
    r"(?:whispers|says|yells|шепчет|говорит|кричит)",
    re.IGNORECASE,
)


def chat_type(prefix):
    """Тип сообщения по тексту префикса (EN и RU клиенты)."""
    p = prefix.lower()
    if not p:
        return "system"
    if "officer" in p or "офицер" in p:
        return "officer"
    if "raid warning" in p or "объявлени" in p:
        return "raid_warning"
    if "raid" in p or "рейд" in p:
        return "raid"
    if "guild" in p or "гильд" in p:
        return "guild"
    if "party" in p or "групп" in p:
        return "party"
    if "whisper" in p or "шепч" in p or "шёпот" in p or p.startswith("to "):
        return "whisper"
    if "yell" in p or "крич" in p:
        return "yell"
    if "emote" in p:
        return "emote"
    if re.search(r"[\[\(|]\s*\d\s*[.,]", p):  # [2. Trade] и прочие каналы
        return "channel"
    if any(k in p for k in ("general", "trade", "lfg", "lookingfor", "общ", "торгов", "поиск")):
        return "channel"
    return "say"


def nick_span(prefix):
    """Спан ника в префиксе: последняя [скобочная] группа, иначе
    "Ник says:" без скобок."""
    span = None
    for m in BRACKET_GROUP_RE.finditer(prefix):
        span = m
    if span is None:
        span = UNBRACKETED_NICK_RE.match(prefix)
    return span


def sample_text_color(img, rect, scale):
    """Цвет текста в прямоугольнике rect (координаты OCR-картинки, img —
    цветной кадр до апскейла): усредняем самые яркие пиксели."""
    x, y, w, h = (int(v / scale) for v in rect)
    crop = img.crop((
        max(0, x), max(0, y),
        min(img.width, x + w), min(img.height, y + h),
    ))
    raw = crop.tobytes()
    px = list(zip(raw[0::3], raw[1::3], raw[2::3]))
    if not px:
        return None
    lum = [r * 3 + g * 6 + b for r, g, b in px]
    peak = max(lum)
    if peak < 400:
        return None  # слишком тёмный фрагмент — текст не нашли
    bright = [p for p, l in zip(px, lum) if l >= peak * 0.75]
    n = len(bright)
    r = sum(p[0] for p in bright) // n
    g = sum(p[1] for p in bright) // n
    b = sum(p[2] for p in bright) // n
    if max(r, g, b) < 110:
        return None  # цвет сольётся с тёмным фоном оверлея
    return f"#{r:02x}{g:02x}{b:02x}"


def mostly_cyrillic(text):
    return len(CYRILLIC_RE.findall(text)) > len(LATIN_RE.findall(text))


class WindowsOcr:
    """Обёртка над Windows.Media.Ocr (встроенный OCR Windows 10/11)."""

    def __init__(self, lang_tag):
        from winrt.windows.globalization import Language
        from winrt.windows.media.ocr import OcrEngine

        engine = None
        try:
            lang = Language(lang_tag)
            if OcrEngine.is_language_supported(lang):
                engine = OcrEngine.try_create_from_language(lang)
        except Exception:
            pass
        if engine is None:
            engine = OcrEngine.try_create_from_user_profile_languages()
        if engine is None:
            raise RuntimeError(
                "Windows OCR недоступен: не установлен ни один языковой пакет с OCR"
            )
        self.engine = engine
        self.max_dim = type(engine).max_image_dimension

    async def recognize(self, pil_image):
        from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
        from winrt.windows.storage.streams import DataWriter

        img = pil_image.convert("RGBA")
        writer = DataWriter()
        writer.write_bytes(img.tobytes())
        bmp = SoftwareBitmap.create_copy_from_buffer(
            writer.detach_buffer(), BitmapPixelFormat.RGBA8, img.width, img.height
        )
        result = await self.engine.recognize_async(bmp)
        lines = []
        for line in result.lines:
            words = []
            for word in line.words:
                r = word.bounding_rect
                words.append((word.text, (r.x, r.y, r.width, r.height)))
            lines.append({"text": line.text, "words": words})
        return lines

    def recognize_sync(self, pil_image):
        if self._loop is None:
            self._loop = asyncio.new_event_loop()
        return self._loop.run_until_complete(self.recognize(pil_image))

    _loop = None


def make_ocr(lang_tag):
    """OCR-движок под платформу (Windows.Media.Ocr или Apple Vision)."""
    if IS_MAC:
        import wow_translator_mac as mac
        return mac.MacOcr(lang_tag)
    return WindowsOcr(lang_tag)


class CaptureWorker(threading.Thread):
    """Фоновый цикл: скриншот области -> OCR -> дедупликация -> перевод -> очередь UI."""

    def __init__(self, cfg, out_queue):
        super().__init__(daemon=True)
        self.cfg = cfg
        self.out = out_queue
        self.stop_event = threading.Event()
        self.pause_event = threading.Event()
        self.seen = set()
        self.recent = deque(maxlen=60)
        self._translator = None
        self._hwnd = None
        self._last_status = None

    def _notify(self, text):
        if text != self._last_status:
            self._last_status = text
            log.info("%s: %s", type(self).__name__, text)
            self.out.put(("status", text))

    def run(self):
        try:
            ocr = make_ocr(self.cfg["ocr_lang"])
        except Exception as e:
            self.out.put(("error", f"OCR не запустился: {e}"))
            return

        while not self.stop_event.is_set():
            region = self.cfg.get("region")
            if self.pause_event.is_set() or not region:
                time.sleep(0.3)
                continue
            started = time.monotonic()
            try:
                self._cycle(ocr, region)
            except Exception as e:
                log.exception("CaptureWorker: ошибка цикла")
                self.out.put(("status", f"ошибка цикла: {e}"))
            # выдерживаем интервал с учётом времени самого цикла
            elapsed = time.monotonic() - started
            delay = max(0.2, self.cfg["poll_interval"] - elapsed)
            self.stop_event.wait(delay)

    def _cycle(self, ocr, region):
        color_img = self._grab(region)
        if color_img is None:
            return
        ocr_img, scale = self._preprocess(color_img, ocr.max_dim)
        lines = ocr.recognize_sync(ocr_img)

        fresh = []
        for msg in self._merge_lines(lines):
            norm = normalize_line(msg["text"])
            if len(norm) < 4:
                continue
            if not self._is_new(norm):
                continue
            self.seen.add(norm)
            self.recent.append(norm)
            fresh.append(msg)
        if len(self.seen) > 3000:
            self.seen = set(self.recent)

        for msg in fresh:
            line = msg["text"]
            prefix, body = split_prefix(line)
            mtype = chat_type(prefix)
            chan = ""
            if mtype == "channel":
                m = CHANNEL_NAME_RE.search(prefix)
                chan = channel_key(m.group(1) if m else "")
                if not channel_allowed(self.cfg, chan):
                    continue
            elif not self.cfg["channels"].get(mtype, True):
                continue
            if mute_match(self.cfg, line):
                continue
            keep = mtype == "whisper" and self.cfg.get("russian_whisper", True)
            translations = {}
            idx_m = re.search(r"[\[\(|]\s*(\d+)\s*[.,]", prefix)
            meta = {"mtype": mtype, "chan": chan, "body": body,
                    "chan_idx": idx_m.group(1) if idx_m else None}
            if not self.cfg.get("auto_translate", True):
                pass  # ручной режим: показываем оригинал, перевод по клику
            elif mostly_cyrillic(body):
                if not keep:
                    continue  # уже по-русски
            else:
                translations, used = translate_for_tabs(self.cfg, meta, body, self._notify)
                meta['translated_by'] = used
                if not translations and not keep:
                    continue
            meta["translations"] = translations
            segments = self._prefix_segments(prefix, msg["words"], color_img, scale, mtype)
            self.out.put(("pair", line, segments, meta))

    def _prefix_segments(self, prefix, words, color_img, scale, mtype):
        """Префикс кусками: всё в цвете типа сообщения, ник — в цвете,
        считанном с экрана (обычно классовый)."""
        if not prefix:
            return []
        tag = "type:" + mtype
        m = nick_span(prefix)
        if not m:
            return [(prefix + " ", tag)]
        nick = m.group(1)
        color = self._nick_color(nick, words, color_img, scale)
        return [
            (prefix[: m.start(1)], tag),
            (nick, "color:" + color if color else tag, nick),
            (prefix[m.end(1):] + " ", tag),
        ]

    def _nick_color(self, nick, words, color_img, scale):
        target = NORM_RE.sub("", nick.lower())
        if len(target) < 2:
            return None
        for wtext, rect in words:
            wnorm = NORM_RE.sub("", wtext.lower())
            if not wnorm:
                continue
            if target in wnorm or (len(wnorm) >= 3 and wnorm in target):
                try:
                    return sample_text_color(color_img, rect, scale)
                except Exception:
                    return None
        return None

    def _screen_grab(self, l, t, r, b):
        return grab_screen_region(l, t, r, b)

    def _grab(self, region):
        """Кадр области чата. Если задано окно игры — снимаем его содержимое
        (region в координатах клиентской области окна), иначе — экран."""
        title = self.cfg.get("window_title")
        l, t, r, b = region
        if not title:
            return self._screen_grab(l, t, r, b)

        if not window_is_game(self._hwnd):
            self._hwnd = game_window(title)
        hwnd = self._hwnd
        if not hwnd:
            self._notify(f"окно «{title}» не найдено — жду")
            return None
        if window_is_minimized(hwnd):
            self._notify("окно игры свёрнуто — жду")
            return None

        full = capture_window(hwnd)
        if full is not None:
            r2, b2 = min(r, full.width), min(b, full.height)
            if r2 - l < 10 or b2 - t < 10:
                self._notify("область вышла за пределы окна — выбери заново")
                return None
            self._notify("слежу за окном игры")
            return full.crop((max(l, 0), max(t, 0), r2, b2))

        # захват окна не сработал — снимаем с экрана, но только пока игра сверху
        if window_is_frontmost(hwnd):
            ox, oy = window_origin(hwnd)
            self._notify("слежу за окном игры (экранный режим)")
            return self._screen_grab(ox + l, oy + t, ox + r, oy + b)
        self._notify("игра не на переднем плане — жду")
        return None

    def _merge_lines(self, lines):
        """Склеивает визуальные строки в сообщения: от таймстампа до таймстампа."""
        lines = [
            {"text": l["text"].strip(), "words": l["words"]}
            for l in lines if l["text"].strip()
        ]
        if not self.cfg.get("merge_by_timestamp", True):
            return lines
        starts = [bool(MSG_START_RE.match(l["text"])) for l in lines]
        if not any(starts):
            return lines  # таймстампов в чате нет — каждая строка отдельно
        messages = []
        current = None
        for line, is_start in zip(lines, starts):
            if is_start:
                if current:
                    messages.append(current)
                current = {"text": line["text"], "words": list(line["words"])}
            elif current is not None:
                current["text"] += " " + line["text"]
                current["words"].extend(line["words"])
            # строки до первого таймстампа — хвост сообщения, уехавшего за
            # верхний край области; его начало уже переводили, пропускаем
        if current:
            messages.append(current)
        return messages

    def _preprocess(self, img, max_dim):
        scale = self.cfg.get("upscale", 2)
        w, h = img.size
        scale = min(scale, max_dim // max(w, 1), max_dim // max(h, 1)) or 1
        if scale > 1:
            img = img.resize((w * scale, h * scale), Image.LANCZOS)
        return ImageOps.autocontrast(img.convert("L")), scale

    def _is_new(self, norm):
        if norm in self.seen:
            return False
        # OCR слегка «дрожит» от кадра к кадру — отсекаем почти-дубликаты
        for old in self.recent:
            if difflib.SequenceMatcher(None, norm, old).ratio() > 0.92:
                return False
        return True


# "7/13 20:15:32.123  [Guild] Nick: text" — так пишет клиент в WoWChatLog.txt
LOG_TIME_RE = re.compile(r"^\d{1,2}[/.]\d{1,2}\s+(\d{1,2}):(\d{2}):\d{2}\.\d+\s+")


class LogTailWorker(threading.Thread):
    """Читает новые строки из WoWChatLog.txt (команда /chatlog в игре).
    Точный текст без OCR; сообщения в логе не переносятся построчно."""

    def __init__(self, cfg, out_queue):
        super().__init__(daemon=True)
        self.cfg = cfg
        self.out = out_queue
        self.stop_event = threading.Event()
        self.pause_event = threading.Event()
        self._translator = None
        self._path = None
        self._pos = None
        self._last_status = None

    def _notify(self, text):
        if text != self._last_status:
            self._last_status = text
            log.info("%s: %s", type(self).__name__, text)
            self.out.put(("status", text))

    def reset(self):
        """Начать чтение с текущего конца файла (при переключении источника)."""
        self._pos = None

    def run(self):
        while not self.stop_event.is_set():
            if self.pause_event.is_set() or not self.cfg.get("chat_log"):
                self.stop_event.wait(0.3)
                continue
            try:
                self._tail()
            except Exception as e:
                log.exception("LogTailWorker: ошибка чтения")
                self._notify(f"ошибка чтения лога: {e}")
            self.stop_event.wait(0.5)

    def _tail(self):
        path = Path(self.cfg["chat_log"])
        try:
            size = path.stat().st_size
        except OSError:
            self._notify("файл лога не найден — включи /chatlog в игре")
            return
        if self._path != path or self._pos is None or self._pos > size:
            # старт/смена файла/усечение: читаем только то, что появится дальше
            self._path, self._pos = path, size
            self._notify("читаю лог чата (жду новые сообщения)")
            return
        if size == self._pos:
            return
        with open(path, "rb") as f:
            f.seek(self._pos)
            chunk = f.read(size - self._pos)
        nl = chunk.rfind(b"\n")
        if nl == -1:
            return  # строка ещё дописывается
        self._pos += nl + 1
        for raw in chunk[: nl + 1].decode("utf-8", errors="replace").splitlines():
            line = raw.strip()
            if line:
                self._handle(line)

    def _handle(self, line):
        m = LOG_TIME_RE.match(line)
        ts = f"[{int(m.group(1)):02d}:{m.group(2)}] " if m else ""
        rest = line[m.end():].strip() if m else line
        prefix, body = split_prefix(rest)
        if len(NORM_RE.sub("", body)) < 3:
            return
        mtype = chat_type(prefix)
        chan = ""
        if mtype == "channel":
            m = CHANNEL_NAME_RE.search(prefix)
            chan = channel_key(m.group(1) if m else "")
            if not channel_allowed(self.cfg, chan):
                return
        elif not self.cfg["channels"].get(mtype, True):
            return
        if mute_match(self.cfg, rest):
            return
        keep = mtype == "whisper" and self.cfg.get("russian_whisper", True)
        translations = {}
        idx_m = re.search(r"[\[\(|]\s*(\d+)\s*[.,]", prefix)
        meta = {"mtype": mtype, "chan": chan, "body": body,
                "chan_idx": idx_m.group(1) if idx_m else None}
        if not self.cfg.get("auto_translate", True):
            pass  # ручной режим: показываем оригинал, перевод по клику
        elif mostly_cyrillic(body):
            if not keep:
                return
        else:
            translations, used = translate_for_tabs(self.cfg, meta, body, self._notify)
            meta['translated_by'] = used
            if not translations and not keep:
                return
        meta["translations"] = translations
        tag = "type:" + mtype
        segments = []
        nick_m = nick_span(prefix) if prefix else None
        if prefix and nick_m:
            segments = [
                (ts + prefix[: nick_m.start(1)], tag),
                (nick_m.group(1), tag, nick_m.group(1)),
                (prefix[nick_m.end(1):] + " ", tag),
            ]
        elif prefix:
            segments = [(ts + prefix + " ", tag)]
        elif ts:
            segments = [(ts, tag)]
        self.out.put(("pair", ts + rest, segments, meta))


# ---------- пиксельный мост (аддон Audarma) ----------

BRIDGE_MAGIC1 = (255, 0, 255)
BRIDGE_MAGIC2 = (0, 255, 0)
ADDON_TYPE_MAP = {
    "SAY": "say", "YELL": "yell", "GUILD": "guild", "OFFICER": "officer",
    "PARTY": "party", "RAID": "raid", "RAID_WARNING": "raid_warning",
    "WHISPER": "whisper", "EMOTE": "emote",
}
ADDON_LABELS = {
    "say": "Сказал", "yell": "Крик", "guild": "Гильдия", "officer": "Офицер",
    "party": "Группа", "raid": "Рейд", "raid_warning": "Рейд!",
    "whisper": "Шёпот", "emote": "Эмоция",
}


def _near(c, target, tol=40):
    return all(abs(a - b) <= tol for a, b in zip(c, target))


def _nib(v):
    return min(15, round(v / 17))


class AddonBridgeWorker(threading.Thread):
    """Считывает сообщения из пиксельной сетки аддона Audarma: точный
    текст в реальном времени, с классовым цветом ников. Полоску находит
    в любом месте окна (или по подсказке /cbpos из аддона)."""

    def __init__(self, cfg, out_queue):
        super().__init__(daemon=True)
        self.cfg = cfg
        self.out = out_queue
        self.stop_event = threading.Event()
        self.pause_event = threading.Event()
        self._translator = None
        self._hwnd = None
        self._anchor = None
        self.last_id = 0
        self.last_seq = None
        self._last_status = None

    def _notify(self, text):
        if text != self._last_status:
            self._last_status = text
            log.info("%s: %s", type(self).__name__, text)
            self.out.put(("status", text))

    def run(self):
        while not self.stop_event.is_set():
            if self.pause_event.is_set():
                self.stop_event.wait(0.3)
                continue
            try:
                self._cycle()
            except Exception as e:
                log.exception("AddonBridgeWorker: ошибка цикла")
                self._notify(f"ошибка моста: {e}")
            self.stop_event.wait(0.3)

    def _cycle(self):
        if not window_is_game(self._hwnd):
            self._hwnd = game_window(self.cfg.get("window_title"))
        if not self._hwnd:
            self._notify("окно игры не найдено — жду")
            return
        if window_is_minimized(self._hwnd):
            self._notify("окно игры свёрнуто — жду")
            return
        img = capture_window(self._hwnd)
        if img is None:
            self._notify("не удалось снять окно игры")
            return
        px = img.load()
        if self._anchor and not self._validate(px, img):
            self._anchor = None
        candidates = []
        if self._anchor is None:
            hint = self.cfg.get("bridge_hint")
            if hint:
                cand = (int(hint[0]), int(hint[1]), float(hint[2]))
                self._anchor = cand
                if not self._validate(px, img):
                    self._anchor = None
            if self._anchor is None:
                candidates = self._find_anchor(px, img)
                log.info("bridge: скан кадра %sx%s, кандидатов: %s",
                         img.width, img.height, len(candidates))
                if not candidates:
                    self._notify("мост не найден — в игре включён аддон Audarma?")
                    return
                self._anchor = candidates.pop(0)
        while True:
            msgs = self._decode(px, img)
            if self._anchor is not None or not candidates:
                break
            self._anchor = candidates.pop(0)  # ложный маркер — пробуем следующий
        for mid, mtype_raw, color, sender, text in msgs:
            self._emit(mtype_raw, color, sender, text)

    def _find_anchor(self, px, img):
        """Кандидаты на позицию сетки по всему кадру. Сначала грубая маска
        «маджентовых» пикселей (быстро, средствами PIL), потом точный скан."""
        r, g, b = img.split()
        mask = ImageChops.multiply(
            ImageChops.multiply(
                r.point(lambda v: 255 if v >= 215 else 0),
                g.point(lambda v: 255 if v <= 40 else 0),
            ),
            b.point(lambda v: 255 if v >= 215 else 0),
        )
        bbox = mask.getbbox()
        if not bbox:
            return []
        x0, y0, x1, y1 = bbox
        x0, y0 = max(0, x0 - 2), max(0, y0 - 2)
        x1, y1 = min(img.width, x1 + 2), min(img.height, y1 + 2)
        found = []
        for y in range(y0, y1):
            for x in range(x0, x1):
                if not _near(px[x, y][:3], BRIDGE_MAGIC1):
                    continue
                # верх и лево ячейки: пропускаем не-угловые пиксели маркера
                if y > 0 and _near(px[x, y - 1][:3], BRIDGE_MAGIC1):
                    continue
                if x > 0 and _near(px[x - 1, y][:3], BRIDGE_MAGIC1):
                    continue
                x2 = x
                while x2 < img.width and _near(px[x2, y][:3], BRIDGE_MAGIC1):
                    x2 += 1
                w = x2 - x
                if not 2 <= w <= 16:
                    continue
                gx = x + w + w // 2
                if gx < img.width and _near(px[gx, y][:3], BRIDGE_MAGIC2):
                    found.append((x, y, float(w)))
                    if len(found) >= 5:
                        return found
        return found

    def _validate(self, px, strip):
        x, y, w = self._anchor
        cx, cy = int(x + w / 2), int(y + w / 2)
        gx = int(x + 1.5 * w)
        if gx >= strip.width or cy >= strip.height:
            return False
        return _near(px[cx, cy][:3], BRIDGE_MAGIC1) and _near(px[gx, cy][:3], BRIDGE_MAGIC2)

    def _decode(self, px, strip):
        ax, ay, cw = self._anchor

        def cell(i, cols):
            col, row = i % cols, i // cols
            x = int(ax + (col + 0.5) * cw)
            y = int(ay + (row + 0.5) * cw)
            if x >= strip.width or y >= strip.height:
                return None
            return px[x, y][:3]

        g1, g2 = cell(2, 9999), cell(3, 9999)
        if g1 is None:
            return []
        cols = rows = data_start = None
        if g2 is not None:
            # формат v2: две ячейки геометрии, ряды до 255 (вертикальные полоски)
            c2 = _nib(g1[0]) * 16 + _nib(g1[1])
            r2 = _nib(g1[2]) * 16 + _nib(g2[0])
            if _nib(g2[1]) == 1 and 4 <= c2 <= 250 and 2 <= r2 <= 250:
                cols, rows, data_start = c2, r2, 4
        if cols is None:
            # старый формат: одна ячейка геометрии, ряды до 15
            c1, r1 = _nib(g1[0]) * 16 + _nib(g1[1]), _nib(g1[2])
            if 10 <= c1 <= 250 and 1 <= r1 <= 15:
                cols, rows, data_start = c1, r1, 3
        if cols is None:
            self._anchor = None
            return []

        def read_bytes(n_bytes):
            out, buf = [], []
            i = data_start
            while len(out) < n_bytes:
                c = cell(i, cols)
                if c is None:
                    return None
                buf.extend(_nib(v) for v in c)
                while len(buf) >= 2 and len(out) < n_bytes:
                    out.append(buf.pop(0) * 16 + buf.pop(0))
                i += 1
            return out

        head = read_bytes(5)
        if head is None or head[0] != 0x43 or head[1] != 0x42:  # 'C' 'B'
            self._anchor = None
            return []
        seq = head[2]
        if seq == self.last_seq:
            return []
        length = head[3] * 256 + head[4]
        if length > cols * rows * 2:
            return []
        full = read_bytes(5 + length + 1)
        if full is None:
            return []
        payload, checksum = full[5:5 + length], full[5 + length]
        x = 0
        for b in payload:
            x ^= b
        if x != checksum:
            return []  # кадр пойман посреди перерисовки — возьмём следующий
        self.last_seq = seq
        log.debug("bridge: seq=%s cols=%s rows=%s payload=%s байт",
                  seq, cols, rows, length)
        self._notify("мост активен — читаю чат из аддона")

        parsed = []
        for m in bytes(payload).decode("utf-8", errors="replace").split("\x02"):
            parts = m.split("\x01")
            if len(parts) != 5:
                continue
            try:
                mid = int(parts[0])
            except ValueError:
                continue
            parsed.append((mid, parts[1], parts[2], parts[3], parts[4]))
        if not parsed:
            return []
        if max(p[0] for p in parsed) < self.last_id:
            # после /reload аддон нумерует заново — иначе все сообщения
            # выглядели бы «уже виденными» и молча отбрасывались
            self.last_id = 0
        result = [p for p in parsed if p[0] > self.last_id]
        if result:
            self.last_id = max(r[0] for r in result)
        return result

    def _emit(self, mtype_raw, color, sender, text):
        text = text.strip()
        if len(NORM_RE.sub("", text)) < 2:
            return
        chan = ""
        chan_idx = None
        if mtype_raw.startswith("CHANNEL"):
            mtype = "channel"
            parts = mtype_raw.split(":", 2)
            idx = parts[1] if len(parts) == 3 else mtype_raw[7:]
            chan_idx = idx or None
            name = parts[2].strip() if len(parts) == 3 else ""
            chan = channel_key(name, idx)
            if not channel_allowed(self.cfg, chan):
                return
            label = chan or "Канал"
        else:
            mtype = ADDON_TYPE_MAP.get(mtype_raw, "say")
            label = ADDON_LABELS.get(mtype, mtype_raw.title())
            if not self.cfg["channels"].get(mtype, True):
                return

        if mute_match(self.cfg, f"{sender}: {text}"):
            return
        # шёпот важен всегда: русский или непереводимый показываем как есть
        keep_untranslated = mtype == "whisper" and self.cfg.get("russian_whisper", True)
        translations = {}
        meta = {"mtype": mtype, "chan": chan, "body": text,
                "chan_idx": chan_idx}
        if not self.cfg.get("auto_translate", True):
            pass  # ручной режим: показываем оригинал, перевод по клику
        elif mostly_cyrillic(text):
            if not keep_untranslated:
                return
        else:
            translations, used = translate_for_tabs(self.cfg, meta, text, self._notify)
            meta['translated_by'] = used
            if not translations and not keep_untranslated:
                return
        meta["translations"] = translations

        ts = time.strftime("[%H:%M] ")
        tag = "type:" + mtype
        nick_tag = "color:#" + color if re.fullmatch(r"[0-9a-fA-F]{6}", color) else tag
        segments = [(f"{ts}[{label}] ", tag)]
        if sender:
            segments += [(sender, nick_tag, sender), (": ", tag)]
        orig = f"{ts}[{label}] {sender}: {text}" if sender else f"{ts}[{label}] {text}"
        self.out.put(("pair", orig, segments, meta))


class RegionSelector:
    """Полноэкранное затемнение: тянешь прямоугольник по области чата."""

    def __init__(self, root, on_done):
        self.on_done = on_done
        self.start = None
        vx, vy, vw, vh = virtual_screen()

        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.geometry(f"{vw}x{vh}+{vx}+{vy}")
        self.win.attributes("-topmost", True)
        self.win.attributes("-alpha", 0.35)
        self.win.configure(bg="black", cursor="crosshair")

        self.canvas = tk.Canvas(self.win, bg="black", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.create_text(
            vw // 2, 60, fill="white", font=("Segoe UI", 16),
            text="Выдели рамкой область чата.  Esc — отмена",
        )
        self.rect = None

        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._drag)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        self.win.bind("<Escape>", lambda e: self._finish(None))
        self.win.focus_force()

    def _press(self, e):
        self.start = (e.x, e.y)
        self.rect = self.canvas.create_rectangle(
            e.x, e.y, e.x, e.y, outline="#00ff88", width=2
        )

    def _drag(self, e):
        if self.rect:
            self.canvas.coords(self.rect, *self.start, e.x, e.y)

    def _release(self, e):
        if not self.start:
            return
        x0 = self.win.winfo_rootx()
        y0 = self.win.winfo_rooty()
        l = min(self.start[0], e.x) + x0
        t = min(self.start[1], e.y) + y0
        r = max(self.start[0], e.x) + x0
        b = max(self.start[1], e.y) + y0
        self._finish([l, t, r, b] if (r - l > 20 and b - t > 20) else None)

    def _finish(self, region):
        self.win.destroy()
        self.on_done(region)


class OverlayApp:
    BG = "#141419"
    FG = "#e8e8ee"

    def __init__(self):
        self.cfg = load_config()
        self.q = queue.Queue()

        self.root = tk.Tk()
        self.root.title("Audarma")
        self.root.geometry("420x520+40+40")
        self.root.configure(bg=self.BG)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", self.cfg["opacity"])
        self.root.minsize(300, 260)

        self._build_ui()
        if self.cfg.get("borderless", True):
            self.root.update_idletasks()
            set_borderless(self.root, True)
        self._apply_ghost()

        self.user_paused = False
        self.worker = CaptureWorker(self.cfg, self.q)
        self.worker.start()
        self.log_worker = LogTailWorker(self.cfg, self.q)
        self.log_worker.start()
        self.bridge_worker = AddonBridgeWorker(self.cfg, self.q)
        self.bridge_worker.start()
        self._apply_source()
        if self.cfg.get("source", "ocr") == "ocr" and not self.cfg.get("region"):
            self.root.after(300, self.pick_region)

        # Ctrl+V/C/X/A в русской раскладке: tkinter сам их не ловит
        self.root.bind_all("<Control-KeyPress>", self._ctrl_hotfix)

        self.root.after(200, self._drain_queue)
        self.root.after(600, self._pin_tick)
        if self.cfg.get("pinned"):
            self.pin_btn.configure(bg="#3d4a7a")
        self.root.protocol("WM_DELETE_WINDOW", self.close)

    # ---------- UI ----------

    def _build_ui(self):
        size = int(self.cfg.get("font_size", 11))
        self.ui_font = tkfont.Font(family="Segoe UI", size=9)
        self.small_font = tkfont.Font(family="Segoe UI", size=max(8, size - 2))
        self.base_font = tkfont.Font(family="Segoe UI", size=size)
        small, base = self.ui_font, self.base_font

        ipx = 16
        self.icons = {
            name: ImageTk.PhotoImage(draw_ui_icon(name, ipx))
            for name in ("plug", "play", "pause", "search", "mountain",
                         "drop", "pin", "clear", "gear", "close")
        }

        bar = tk.Frame(self.root, bg=self.BG)
        bar.pack(fill="x", padx=6, pady=(6, 0))

        def ibtn(icon, cmd, side="left", **kw):
            b = tk.Button(
                bar, image=self.icons[icon], command=cmd, bg="#26262e",
                activebackground="#33333d", relief="flat", padx=6, pady=3,
                borderwidth=0, **kw,
            )
            b.pack(side=side, padx=(0, 4) if side == "left" else (4, 0))
            return b

        self.src_btn = tk.Button(
            bar, image=self.icons["plug"], text=" OCR", compound="left",
            command=self.toggle_source, bg="#26262e", fg=self.FG,
            activebackground="#33333d", activeforeground=self.FG,
            relief="flat", padx=8, pady=2, borderwidth=0, font=small,
        )
        self.src_btn.pack(side="left", padx=(0, 4))
        self.pause_btn = ibtn("pause", self.toggle_pause)
        self.search_btn = ibtn("search", self.toggle_search)
        self.dungeon_btn = ibtn("mountain", self.open_dungeons)
        self.ghost_btn = ibtn("drop", self.toggle_ghost)
        self.pin_btn = ibtn("pin", self.toggle_pinned)
        ibtn("clear", self.clear_log)
        ibtn("close", self.close, side="right")
        ibtn("gear", self.open_settings, side="right")

        # статус-индикатор: зелёный — работает, жёлтый — ждёт, красный — беда
        self.status_text = ""
        self.status_dot = tk.Canvas(bar, width=14, height=14, bg=self.BG,
                                    highlightthickness=0)
        self._dot_id = self.status_dot.create_oval(3, 3, 11, 11,
                                                   fill="#e0b23f", outline="")
        self.status_dot.pack(side="right", padx=(4, 6))
        self.status_dot.bind("<Enter>", self._dot_tip_show)
        self.status_dot.bind("<Leave>", self._dot_tip_hide)

        # без заголовка окно таскаем за верхнюю панель
        bar.bind("<ButtonPress-1>", self._drag_start)
        bar.bind("<B1-Motion>", self._drag_move)

        # ---- вкладки ----
        self.tabbar = tk.Frame(self.root, bg=self.BG)
        self.tabbar.pack(fill="x", padx=6, pady=(6, 0))
        # tabs_holder упаковывается ПОСЛЕДНИМ (в конце _build_ui): иначе при
        # крупном шрифте растянутая область сообщений выталкивает поле ввода
        self.tabs_holder = tk.Frame(self.root, bg=self.BG)
        self.tabs = []
        self.active_tab = 0
        self._rt_cache = {}
        self._pill_cache = {}
        self.history = deque(maxlen=400)
        for _ in self.cfg["tabs"]:
            self._make_tab_widget()
        self._rebuild_tabbar()
        self._select_tab(0)

        # ---- поле ответа (перевод RU -> EN) ----
        entry_row = tk.Frame(self.root, bg=self.BG)
        entry_row.pack(fill="x", padx=6, pady=(0, 6), side="bottom")
        self.entry = tk.Entry(
            entry_row, bg="#1d1d24", fg=self.FG, insertbackground=self.FG,
            relief="flat", font=base,
        )
        self.entry.pack(side="left", fill="x", expand=True, ipady=5)
        self.entry.bind("<Return>", self.translate_outgoing)
        tk.Button(
            entry_row, text="EN", command=self.translate_outgoing,
            bg="#3d4a7a", fg=self.FG, relief="flat", padx=12, font=small,
            activebackground="#4a5a94", activeforeground=self.FG,
        ).pack(side="left", padx=(4, 0))

        # ---- поиск-фильтр (скрыт, открывается кнопкой-лупой) ----
        self.search_row = tk.Frame(self.root, bg=self.BG)
        self.search_visible = False
        self.search_var = tk.StringVar()
        se = tk.Entry(
            self.search_row, bg="#1d1d24", fg=self.FG,
            insertbackground=self.FG, relief="flat", font=base,
            textvariable=self.search_var,
        )
        se.pack(side="left", fill="x", expand=True, ipady=4, padx=(0, 4))
        se.bind("<KeyRelease>", lambda e: self._search_changed())
        se.bind("<Escape>", lambda e: self.toggle_search())
        self.search_entry = se
        self.search_count = tk.Label(self.search_row, text="", bg=self.BG,
                                     fg="#888", font=small)
        self.search_count.pack(side="left")

        # область сообщений — последней: ей достаётся оставшееся место
        self.tabs_holder.pack(fill="both", expand=True, padx=6, pady=(2, 4))
        self._update_dungeon_btn()

    # ---------- статус ----------

    def set_status(self, text):
        self.status_text = text or ""
        low = self.status_text.lower()
        if any(k in low for k in ("не найден", "ошибка", "недоступ",
                                  "не удалось", "вышла")):
            color = "#e05555"
        elif any(k in low for k in ("жду", "свёрнут", "паузе", "выбери", "ищу")):
            color = "#e0b23f"
        else:
            color = "#58c470"
        self.status_dot.itemconfigure(self._dot_id, fill=color)

    def _dot_tip_show(self, event):
        self._dot_tip_hide()
        tip = tk.Toplevel(self.root)
        tip.overrideredirect(True)
        tip.attributes("-topmost", True)
        tk.Label(
            tip, text=self.status_text or "нет статуса", bg="#26262e",
            fg=self.FG, font=self.ui_font, padx=8, pady=4,
        ).pack()
        tip.geometry(f"+{event.x_root + 12}+{event.y_root + 12}")
        self._dot_tip = tip

    def _dot_tip_hide(self, event=None):
        if getattr(self, "_dot_tip", None):
            self._dot_tip.destroy()
            self._dot_tip = None

    def _set_opacity(self, value):
        self.cfg["opacity"] = float(value)
        if int(self.cfg.get("ghost") or 0) == 0:
            self.root.attributes("-alpha", self.cfg["opacity"])
        save_config(self.cfg)

    def _apply_font_size(self, size):
        try:
            size = max(8, min(24, int(size)))
        except (ValueError, tk.TclError):
            return
        self.cfg["font_size"] = size
        self.base_font.configure(size=size)
        self.small_font.configure(size=max(8, size - 2))
        save_config(self.cfg)

    def _ctrl_hotfix(self, e):
        """Ctrl+V/C/X/A при нелатинской раскладке: штатные бинды tkinter
        завязаны на латинские keysym и в русской раскладке молчат."""
        if e.keysym.lower() in ("v", "c", "x", "a"):
            return  # латинская раскладка — сработают штатные бинды
        actions = {86: "<<Paste>>", 67: "<<Copy>>",
                   88: "<<Cut>>", 65: "<<SelectAll>>"}
        event = actions.get(e.keycode)
        if event:
            try:
                e.widget.event_generate(event)
            except tk.TclError:
                pass
            return "break"

    def _drag_start(self, e):
        self._drag_off = (
            e.x_root - self.root.winfo_x(),
            e.y_root - self.root.winfo_y(),
        )

    def _drag_move(self, e):
        self.root.geometry(
            f"+{e.x_root - self._drag_off[0]}+{e.y_root - self._drag_off[1]}"
        )

    # ---------- настройки (шестерёнка) ----------

    def open_settings(self):
        if getattr(self, "_settings_win", None) and self._settings_win.winfo_exists():
            self._settings_win.lift()
            return
        win = tk.Toplevel(self.root)
        self._settings_win = win
        win.title("Настройки")
        win.configure(bg=self.BG)
        win.attributes("-topmost", True)
        win.geometry(
            f"+{self.root.winfo_rootx() + 30}+{self.root.winfo_rooty() + 50}"
        )
        win.resizable(False, False)

        def header(text):
            tk.Label(win, text=text, bg=self.BG, fg="#7f7f8c",
                     font=self.ui_font).pack(anchor="w", padx=12, pady=(10, 2))
            tk.Frame(win, bg="#26262e", height=1).pack(fill="x", padx=12)

        def dark_btn(parent, text, cmd):
            return tk.Button(
                parent, text=text, command=cmd, bg="#26262e", fg=self.FG,
                activebackground="#33333d", activeforeground=self.FG,
                relief="flat", font=self.ui_font, padx=10,
            )

        # --- Источник ---
        header("ИСТОЧНИК ЧАТА")
        src_var = tk.StringVar(value=self.cfg.get("source", "ocr"))

        def on_src():
            ok = self.set_source(src_var.get())
            if not ok:
                src_var.set(self.cfg.get("source", "ocr"))

        for val, label in (
            ("addon", "ADDON — аддон Audarma (точно и мгновенно)"),
            ("ocr", "OCR — распознавание области экрана"),
            ("log", "CHAT — лог WoWChatLog.txt (может запаздывать)"),
        ):
            tk.Radiobutton(
                win, text=label, value=val, variable=src_var, command=on_src,
                bg=self.BG, fg="#ccc", activebackground=self.BG,
                activeforeground=self.FG, selectcolor="#26262e",
                font=self.ui_font, relief="flat", highlightthickness=0,
                anchor="w",
            ).pack(fill="x", padx=12, pady=1)
        srcrow = tk.Frame(win, bg=self.BG)
        srcrow.pack(fill="x", padx=12, pady=(3, 0))
        dark_btn(srcrow, "Область чата (для OCR)…", self.pick_region).pack(side="left")
        dark_btn(srcrow, "Файл лога…", self.choose_log).pack(side="left", padx=(6, 0))

        # --- Переводчик ---
        header("ПЕРЕВОДЧИК")

        def reset_translators():
            reset_translator_cache()

        tr_var = tk.StringVar(value=self.cfg.get("translator", "google"))

        def on_tr():
            self.cfg["translator"] = tr_var.get()
            save_config(self.cfg)
            reset_translators()
            kind = self.cfg["translator"]
            key_field = {"deepl": "deepl_api_key", "gemini": "gemini_api_key"}
            if kind in key_field and not self.cfg.get(key_field[kind], "").strip():
                self.set_status(f"{kind}: введи API-ключ, пока работает Google")

        for val, label in (
            ("google", "Google Translate — без ключа"),
            ("deepl", "DeepL — точнее, нужен API-ключ"),
            ("gemini", "Gemini — нейроперевод с WoW-промптом, нужен ключ"),
        ):
            tk.Radiobutton(
                win, text=label, value=val, variable=tr_var, command=on_tr,
                bg=self.BG, fg="#ccc", activebackground=self.BG,
                activeforeground=self.FG, selectcolor="#26262e",
                font=self.ui_font, relief="flat", highlightthickness=0,
                anchor="w",
            ).pack(fill="x", padx=12, pady=1)

        def key_row(label, cfg_key, hint, checker):
            """Поле ключа + глаз + «Проверить» + строка результата.
            checker(key) -> (ok, extra_cfg_dict, message)."""
            row = tk.Frame(win, bg=self.BG)
            row.pack(fill="x", padx=12, pady=(2, 0))
            tk.Label(row, text=label, bg=self.BG, fg="#888",
                     font=self.ui_font, width=12, anchor="w").pack(side="left")
            var = tk.StringVar(value=self.cfg.get(cfg_key, ""))
            entry = tk.Entry(
                row, textvariable=var, bg="#1d1d24", fg=self.FG,
                insertbackground=self.FG, relief="flat", font=self.ui_font,
                show="•",
            )
            entry.pack(side="left", fill="x", expand=True, ipady=2, padx=(6, 4))

            def toggle_eye():
                hidden = entry.cget("show") == "•"
                entry.configure(show="" if hidden else "•")
                eye.configure(fg=self.FG if hidden else "#888")

            eye = tk.Button(
                row, text="👁", command=toggle_eye, bg="#26262e", fg="#888",
                activebackground="#33333d", activeforeground=self.FG,
                relief="flat", font=self.ui_font, padx=6,
            )
            eye.pack(side="left", padx=(0, 4))

            result = tk.Label(win, text=hint, bg=self.BG, fg="#555",
                              font=self.ui_font)

            def check():
                key = var.get().strip()
                if not key:
                    result.configure(text="введи ключ", fg="#e0b23f")
                    return
                result.configure(text="проверяю…", fg="#888")

                def work():
                    ok, extra, msg = checker(key)

                    def apply():
                        if not win.winfo_exists():
                            return
                        if ok:
                            self.cfg[cfg_key] = key
                            self.cfg.update(extra)
                            save_config(self.cfg)
                            reset_translators()
                            result.configure(text=msg, fg="#58c470")
                        else:
                            result.configure(text=msg, fg="#e05555")

                    self.root.after(0, apply)

                threading.Thread(target=work, daemon=True).start()

            tk.Button(
                row, text="Проверить", command=check, bg="#3d4a7a",
                fg=self.FG, activebackground="#4a5a94",
                activeforeground=self.FG, relief="flat", font=self.ui_font,
                padx=8,
            ).pack(side="left")
            result.pack(anchor="w", padx=12)

            def save_key(*_):
                self.cfg[cfg_key] = var.get().strip()
                save_config(self.cfg)
                reset_translators()

            entry.bind("<Return>", lambda e: check())
            entry.bind("<FocusOut>", save_key)

        def deepl_checker(key):
            ok, host, msg = deepl_check_key(key)
            return ok, {"deepl_endpoint": host} if ok else {}, msg

        def gemini_checker(key):
            ok, msg = gemini_check_key(key)
            return ok, {}, msg

        key_row("DeepL ключ:", "deepl_api_key",
                "ключ на deepl.com/pro-api; бесплатно 500 тыс. знаков/мес",
                deepl_checker)
        key_row("Gemini ключ:", "gemini_api_key",
                "ключ на aistudio.google.com/apikey; ~1500 переводов в день бесплатно",
                gemini_checker)

        # --- Вид ---
        header("ВИД")
        vrow = tk.Frame(win, bg=self.BG)
        vrow.pack(fill="x", padx=12, pady=(4, 0))
        tk.Label(vrow, text="шрифт", bg=self.BG, fg="#888",
                 font=self.ui_font).pack(side="left")
        font_var = tk.IntVar(value=int(self.cfg.get("font_size", 11)))
        spin = tk.Spinbox(
            vrow, from_=8, to=24, width=3, textvariable=font_var,
            command=lambda: self._apply_font_size(font_var.get()),
            bg="#1d1d24", fg=self.FG, buttonbackground="#26262e",
            relief="flat", font=self.ui_font, insertbackground=self.FG,
        )
        spin.pack(side="left", padx=(6, 0))
        spin.bind("<Return>", lambda e: self._apply_font_size(font_var.get()))
        spin.bind("<FocusOut>", lambda e: self._apply_font_size(font_var.get()))
        tk.Label(vrow, text="прозрачность", bg=self.BG, fg="#888",
                 font=self.ui_font).pack(side="left", padx=(14, 2))
        op = tk.Scale(
            vrow, from_=0.3, to=1.0, resolution=0.05, orient="horizontal",
            showvalue=False, length=90, bg=self.BG, troughcolor="#26262e",
            highlightthickness=0, command=self._set_opacity,
        )
        op.set(self.cfg["opacity"])
        op.pack(side="left")

        def check(text, key, extra=None):
            var = tk.BooleanVar(value=bool(self.cfg.get(key, True)))

            def flip():
                self.cfg[key] = bool(var.get())
                save_config(self.cfg)
                if extra:
                    extra(self.cfg[key])

            tk.Checkbutton(
                win, text=text, variable=var, command=flip, bg=self.BG,
                fg="#ccc", activebackground=self.BG, activeforeground=self.FG,
                selectcolor="#26262e", font=self.ui_font, relief="flat",
                highlightthickness=0, anchor="w",
            ).pack(fill="x", padx=12, pady=1)

        check("Показывать оригинал над переводом", "show_original",
              extra=lambda v: self._rerender_all())
        check("Окно без рамки", "borderless",
              extra=lambda v: self._reapply_frame())

        # --- Каналы ---
        header("КАНАЛЫ И ВКЛАДКИ")
        crow = tk.Frame(win, bg=self.BG)
        crow.pack(fill="x", padx=12, pady=(4, 0))
        dark_btn(crow, "Каналы перевода…", self.open_channels).pack(side="left")
        dark_btn(crow, "Данжи и аббревиатуры…", self.open_dungeons).pack(
            side="left", padx=(6, 0))
        tk.Label(
            win, text="Вкладки: «+» добавляет, правый клик по вкладке — её настройки",
            bg=self.BG, fg="#666", font=self.ui_font,
        ).pack(anchor="w", padx=12, pady=(4, 0))

        tk.Button(
            win, text="Готово", command=win.destroy, bg="#26262e", fg=self.FG,
            activebackground="#33333d", activeforeground=self.FG,
            relief="flat", font=self.ui_font, padx=14,
        ).pack(pady=(12, 10))

    def choose_log(self):
        picked = filedialog.askopenfilename(
            title="Выбери WoWChatLog.txt (в игре включи /chatlog)",
            filetypes=[("Логи чата", "*.txt"), ("Все файлы", "*.*")],
        )
        if picked:
            self.cfg["chat_log"] = picked
            save_config(self.cfg)
            if self.cfg.get("source") == "log":
                self.log_worker.reset()

    def set_source(self, source):
        """Переключить источник; False, если не вышло (не выбран файл лога)."""
        if source == "log":
            log_path = self.cfg.get("chat_log")
            if not log_path or not Path(log_path).exists():
                self.choose_log()
            if not self.cfg.get("chat_log"):
                return False
            self.log_worker.reset()
        self.cfg["source"] = source
        save_config(self.cfg)
        self._apply_source()
        return True

    def _rt_icon(self, n):
        px = max(10, int(self.cfg.get("font_size", 11) * 1.5))
        key = (n, px)
        if key not in self._rt_cache:
            self._rt_cache[key] = ImageTk.PhotoImage(draw_rt_icon(n, px))
        return self._rt_cache[key]

    # ---------- вкладки ----------

    @property
    def text(self):
        return self.tabs[self.active_tab]["text"]

    def _make_tab_widget(self):
        frame = tk.Frame(self.tabs_holder, bg=self.BG)
        ghost_full = int(self.cfg.get("ghost") or 0) == 2
        text = tk.Text(
            frame, bg=self.BG if ghost_full else "#0d0d12",
            fg=self.FG, wrap="word", relief="flat",
            font=self.base_font, padx=8, pady=6, state="disabled",
            cursor="arrow",
        )
        text.pack(fill="both", expand=True)
        # скроллбар скрыт: появляется при колесе или наведении на правый край
        scroll = tk.Scrollbar(frame, command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        hover = tk.Frame(frame, width=12,
                         bg=self.BG if ghost_full else "#0d0d12")
        hover.place(relx=1.0, rely=0, relheight=1.0, anchor="ne")
        tab = {"frame": frame, "text": text, "scroll": scroll,
               "hover": hover, "hide_job": None}

        def wheel(e, scroll_too=False):
            if scroll_too:
                text.yview_scroll(int(-e.delta / 120), "units")
            self._show_scroll(tab)

        text.bind("<MouseWheel>", wheel, add="+")
        hover.bind("<MouseWheel>", lambda e: wheel(e, True))
        hover.bind("<Enter>", lambda e: self._show_scroll(tab))
        scroll.bind("<Enter>", lambda e: self._cancel_scroll_hide(tab))
        scroll.bind("<Motion>", lambda e: self._cancel_scroll_hide(tab))
        scroll.bind("<Leave>", lambda e: self._show_scroll(tab))
        text.tag_configure("orig", foreground="#7a7a88", font=self.small_font)
        text.tag_configure("trans", foreground=self.FG)
        text.tag_configure("out", foreground="#7dd87d")
        text.tag_configure("err", foreground="#e07a7a")
        text.tag_configure("hit", background="#4a4420")
        text.tag_configure("hit_cur", background="#6b5f1e")
        for name, color in self.cfg["chat_colors"].items():
            text.tag_configure("type:" + name, foreground=color)
        text._dyn_tags = set()
        text._nick_tags = set()
        text._msg_tags = set()
        self.tabs.append(tab)

    def _show_scroll(self, tab):
        tab["scroll"].place(relx=1.0, rely=0, relheight=1.0, anchor="ne",
                            width=13)
        self._cancel_scroll_hide(tab)
        tab["hide_job"] = self.root.after(
            1500, lambda: self._hide_scroll(tab))

    def _cancel_scroll_hide(self, tab):
        if tab["hide_job"]:
            self.root.after_cancel(tab["hide_job"])
            tab["hide_job"] = None

    def _hide_scroll(self, tab):
        tab["hide_job"] = None
        tab["scroll"].place_forget()

    def toggle_pinned(self):
        self.cfg["pinned"] = not self.cfg.get("pinned")
        save_config(self.cfg)
        self.pin_btn.configure(
            bg="#3d4a7a" if self.cfg["pinned"] else "#26262e")

    def _is_our_window(self, hwnd):
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value == os.getpid()

    def _pin_tick(self):
        """Булавка: оверлей виден только пока активна игра (или сам оверлей)."""
        try:
            if self.cfg.get("pinned") and not getattr(self, "_selector_active", False):
                hw = getattr(self, "_pin_hwnd", None)
                if not (hw and user32.IsWindow(hw)):
                    hw = find_window_by_title(
                        self.cfg.get("window_title") or "World of Warcraft")
                    self._pin_hwnd = hw
                show = True
                if hw:
                    if user32.IsIconic(hw):
                        show = False
                    else:
                        fg = user32.GetForegroundWindow()
                        show = fg == hw or (fg and self._is_our_window(fg))
                if show and getattr(self, "_pin_hidden", False):
                    self._pin_hidden = False
                    self.root.deiconify()
                    self.root.attributes("-topmost", True)
                    for t in getattr(self, "_pin_tops", []):
                        if t.winfo_exists():
                            t.deiconify()
                elif not show and not getattr(self, "_pin_hidden", False):
                    self._pin_hidden = True
                    self._pin_tops = [
                        t for t in self.root.winfo_children()
                        if isinstance(t, tk.Toplevel) and t.winfo_viewable()
                    ]
                    for t in self._pin_tops:
                        t.withdraw()
                    self.root.withdraw()
            elif getattr(self, "_pin_hidden", False):
                # булавку сняли, пока окно было спрятано — возвращаем
                self._pin_hidden = False
                self.root.deiconify()
                self.root.attributes("-topmost", True)
        finally:
            self.root.after(400, self._pin_tick)

    def toggle_ghost(self):
        self.cfg["ghost"] = (int(self.cfg.get("ghost") or 0) + 1) % 3
        save_config(self.cfg)
        self._apply_ghost()
        self.set_status({
            0: "фон: полный",
            1: "фон: полупрозрачный",
            2: "фон: прозрачный (кликай по полоске слева от сообщения)",
        }[self.cfg["ghost"]])

    def _reapply_frame(self):
        """Рамка окна по текущему режиму: полная прозрачность = без рамок."""
        if int(self.cfg.get("ghost") or 0) == 2:
            set_borderless(self.root, True, thickframe=False)
        else:
            set_borderless(self.root, self.cfg.get("borderless", True))

    def _apply_ghost(self):
        """Капля, три режима: 0 — полный фон, 1 — полупрозрачное окно,
        2 — фон насквозь прозрачный (текст и кнопки чёткие)."""
        mode = int(self.cfg.get("ghost") or 0)
        if mode == 2:
            self.root.attributes("-alpha", 1.0)
            self.root.attributes("-transparentcolor", self.BG)
        elif mode == 1:
            self.root.attributes("-transparentcolor", "")
            self.root.attributes("-alpha", 0.62)
        else:
            self.root.attributes("-transparentcolor", "")
            self.root.attributes("-alpha", self.cfg.get("opacity", 0.92))
        self._reapply_frame()
        text_bg = self.BG if mode == 2 else "#0d0d12"
        for tab in self.tabs:
            tab["text"].configure(bg=text_bg)
            tab["hover"].configure(bg=text_bg)
        self.ghost_btn.configure(
            bg={0: "#26262e", 1: "#35507a", 2: "#3d4a7a"}[mode])

    def _pill(self, text, active):
        """Округлая подложка вкладки (рисуем с 2x запасом и сглаживаем)."""
        key = (text, bool(active))
        if key not in self._pill_cache:
            w = self.ui_font.measure(text) + 30
            h = 24
            img = Image.new("RGBA", (w * 2, h * 2), (0, 0, 0, 0))
            d = ImageDraw.Draw(img)
            d.rounded_rectangle(
                (0, 0, w * 2 - 1, h * 2 - 1), radius=h,
                fill="#4a5db0" if active else "#22222b",
                outline="#5d70c4" if active else "#2e2e3a", width=2,
            )
            self._pill_cache[key] = ImageTk.PhotoImage(
                img.resize((w, h), Image.LANCZOS)
            )
        return self._pill_cache[key]

    def _rebuild_tabbar(self):
        for w in self.tabbar.winfo_children():
            w.destroy()
        for i, tcfg in enumerate(self.cfg["tabs"]):
            active = i == self.active_tab
            b = tk.Button(
                self.tabbar, image=self._pill(tcfg["name"], active),
                text=tcfg["name"], compound="center",
                command=lambda i=i: self._select_tab(i),
                fg=self.FG if active else "#9a9aa8", bg=self.BG,
                activebackground=self.BG, activeforeground=self.FG,
                relief="flat", borderwidth=0, highlightthickness=0,
                font=self.ui_font, cursor="hand2",
            )
            b.pack(side="left", padx=(0, 4))
            b.bind("<Button-3>", lambda e, i=i: self._edit_tab(i))
        tk.Button(
            self.tabbar, image=self._pill("  +  ", False), text="+",
            compound="center", command=self._add_tab, fg="#9a9aa8",
            bg=self.BG, activebackground=self.BG, activeforeground=self.FG,
            relief="flat", borderwidth=0, highlightthickness=0,
            font=self.ui_font, cursor="hand2",
        ).pack(side="left")

    def _select_tab(self, i):
        self.active_tab = max(0, min(i, len(self.tabs) - 1))
        for j, tab in enumerate(self.tabs):
            if j == self.active_tab:
                tab["frame"].pack(fill="both", expand=True)
            else:
                tab["frame"].pack_forget()
        self._rebuild_tabbar()

    def _add_tab(self):
        self.cfg["tabs"].append({
            "name": f"Вкладка {len(self.cfg['tabs']) + 1}",
            "types": [key for key, _ in CHANNEL_TYPES],
            "channels": [],
        })
        self._make_tab_widget()
        save_config(self.cfg)
        self._select_tab(len(self.tabs) - 1)
        self._rerender_all()
        self._edit_tab(self.active_tab)

    def _edit_tab(self, i):
        """Настройка вкладки (правый клик по ней): имя и что в неё попадает."""
        tcfg = self.cfg["tabs"][i]
        win = tk.Toplevel(self.root)
        win.title("Вкладка")
        win.configure(bg=self.BG)
        win.attributes("-topmost", True)
        win.geometry(
            f"+{self.root.winfo_rootx() + 30}+{self.root.winfo_rooty() + 60}"
        )
        win.resizable(False, False)

        top = tk.Frame(win, bg=self.BG)
        top.pack(fill="x", padx=12, pady=(10, 4))
        tk.Label(top, text="Название:", bg=self.BG, fg="#888",
                 font=self.ui_font).pack(side="left")
        name_var = tk.StringVar(value=tcfg["name"])
        tk.Entry(
            top, textvariable=name_var, bg="#1d1d24", fg=self.FG,
            insertbackground=self.FG, relief="flat", font=self.ui_font,
            width=16,
        ).pack(side="left", padx=(6, 0), ipady=2)

        type_vars, chan_vars = {}, {}
        tr_tab_var = tk.StringVar(value=tcfg.get("translator") or "default")

        def save(*_):
            name = name_var.get().strip()
            if name:
                tcfg["name"] = name
            tcfg["types"] = [k for k, v in type_vars.items() if v.get()]
            tcfg["channels"] = [k for k, v in chan_vars.items() if v.get()]
            tr = tr_tab_var.get()
            tcfg["translator"] = None if tr == "default" else tr
            save_config(self.cfg)
            self._rebuild_tabbar()
            self._rerender_all()

        name_var.trace_add("write", save)

        tk.Label(win, text="Переводчик этой вкладки:", bg=self.BG, fg="#888",
                 font=self.ui_font).pack(anchor="w", padx=12, pady=(6, 2))
        trrow = tk.Frame(win, bg=self.BG)
        trrow.pack(fill="x", padx=12)
        for val, lbl in (("default", "как в настройках"), ("google", "Google"),
                         ("deepl", "DeepL"), ("gemini", "Gemini")):
            tk.Radiobutton(
                trrow, text=lbl, value=val, variable=tr_tab_var, command=save,
                bg=self.BG, fg="#ccc", activebackground=self.BG,
                activeforeground=self.FG, selectcolor="#26262e",
                font=self.ui_font, relief="flat", highlightthickness=0,
            ).pack(side="left", padx=(0, 6))

        tk.Label(win, text="В эту вкладку попадают:", bg=self.BG, fg="#888",
                 font=self.ui_font).pack(anchor="w", padx=12, pady=(6, 2))

        def checkbox(text, var, color, indent=12):
            tk.Checkbutton(
                win, text=text, variable=var, command=save, bg=self.BG,
                fg=color, activebackground=self.BG, activeforeground=color,
                selectcolor="#26262e", font=self.ui_font, relief="flat",
                highlightthickness=0, anchor="w",
            ).pack(fill="x", padx=(indent, 12), pady=1)

        for key, label in CHANNEL_TYPES:
            var = tk.BooleanVar(value=key in tcfg["types"])
            type_vars[key] = var
            checkbox(label, var, self.cfg["chat_colors"].get(key, self.FG))
            if key == "channel":
                chan_color = self.cfg["chat_colors"].get("channel", self.FG)
                for name in sorted(self.cfg["custom_channels"]):
                    cvar = tk.BooleanVar(value=name in tcfg["channels"])
                    chan_vars[name] = cvar
                    checkbox(name, cvar, chan_color, indent=32)

        btns = tk.Frame(win, bg=self.BG)
        btns.pack(fill="x", pady=(8, 10), padx=12)
        if len(self.cfg["tabs"]) > 1:
            def delete():
                win.destroy()
                self.cfg["tabs"].pop(i)
                tab = self.tabs.pop(i)
                tab["frame"].destroy()
                save_config(self.cfg)
                self._select_tab(0)

            tk.Button(
                btns, text="Удалить вкладку", command=delete, bg="#26262e",
                fg="#c66", activebackground="#33333d", activeforeground="#e88",
                relief="flat", font=self.ui_font, padx=10,
            ).pack(side="left")
        tk.Button(
            btns, text="Готово", command=win.destroy, bg="#26262e",
            fg=self.FG, activebackground="#33333d", activeforeground=self.FG,
            relief="flat", font=self.ui_font, padx=12,
        ).pack(side="right")

    # ---------- фильтры: поиск и данжи ----------

    def toggle_search(self):
        self.search_visible = not self.search_visible
        if self.search_visible:
            self.search_row.pack(fill="x", padx=6, pady=(0, 4), side="bottom",
                                 before=self.tabs_holder)
            self.search_btn.configure(bg="#3d4a7a")
            self.search_entry.focus_set()
        else:
            self.search_row.pack_forget()
            self.search_btn.configure(bg="#26262e")
            self.search_var.set("")
            self._rerender_all()

    def _search_changed(self):
        if getattr(self, "_search_job", None):
            self.root.after_cancel(self._search_job)
        self._search_job = self.root.after(250, self._rerender_all)

    def _dungeon_patterns(self):
        sel = tuple(self.cfg.get("dungeon_filter") or [])
        if getattr(self, "_dg_key", None) != sel:
            pats = []
            for name in sel:
                for a in self.cfg["dungeons"].get(name, []):
                    pats.append(re.compile(
                        r"(?<![a-zа-яё0-9])" + re.escape(a.lower())
                        + r"(?![a-zа-яё0-9])"
                    ))
            self._dg_key, self._dg_pats = sel, pats
        return self._dg_pats

    def _entry_visible(self, entry):
        """Проходит ли сообщение активные фильтры (поиск + данжи)."""
        if entry["kind"] != "pair":
            return True
        text = entry["plain"]
        if self.search_visible:
            term = self.search_var.get().strip().lower()
            if term and term not in text:
                return False
        if self.cfg.get("dungeon_filter"):
            if not any(p.search(text) for p in self._dungeon_patterns()):
                return False
        return True

    def _entry_chunks(self, entry, tcfg=None):
        if entry["kind"] == "pair":
            meta = entry.get("meta") or {}
            segs = list(entry["segments"])
            tag = ("type:" + meta["mtype"]) if meta.get("mtype") else (
                segs[-1][1] if segs else "trans")
            # полоска-«ручка» в цвет канала: удобная цель для клика,
            # особенно при полностью прозрачном фоне
            bar = ("▌ ", tag)
            body = meta.get("body", "")
            if "translations" in meta:
                # у каждой вкладки может быть свой переводчик
                prov = effective_provider(
                    self.cfg, (tcfg or {}).get("translator"))
                shown = meta["translations"].get(prov) or body
                if entry.get("show_source"):
                    shown = body
                chunks = [bar]
                if (entry["orig"] and shown != body
                        and self.cfg.get("show_original", True)):
                    chunks.append((entry["orig"] + "\n", "orig"))
                chunks.extend(segs)
                chunks += [(shown, tag), ("\n\n", "trans")]
                return chunks
            # старый формат: перевод уже внутри segments
            if entry.get("show_source") and body:
                return [bar] + segs[:-1] + [(body, segs[-1][1]), ("\n\n", "trans")]
            chunks = [bar]
            if entry["orig"] and self.cfg.get("show_original", True):
                chunks.append((entry["orig"] + "\n", "orig"))
            chunks.extend(segs)
            chunks.append(("\n\n", "trans"))
            return chunks
        if entry["kind"] == "out":
            return [(f"Ты: {entry['orig']}\n", "orig"),
                    (entry["trans"] + "\n\n", "out")]
        return [(entry["text"] + "\n", "err")]

    def _rerender_all(self):
        visible_pairs = 0
        for entry in self.history:
            if entry["kind"] == "pair" and self._entry_visible(entry):
                visible_pairs += 1
        for tcfg, tab in zip(self.cfg["tabs"], self.tabs):
            w = tab["text"]
            w.configure(state="normal")
            w.delete("1.0", "end")
            w.configure(state="disabled")
            for entry in self.history:
                if entry["kind"] == "pair" and not tab_matches(tcfg, entry["meta"]):
                    continue
                if not self._entry_visible(entry):
                    continue
                self._append_to(w, self._entry_chunks(entry, tcfg), entry)
        if self.search_visible:
            term = self.search_var.get().strip()
            self.search_count.configure(text=str(visible_pairs) if term else "")

    def _update_dungeon_btn(self):
        active = bool(self.cfg.get("dungeon_filter"))
        self.dungeon_btn.configure(bg="#3d4a7a" if active else "#26262e")

    def open_dungeons(self):
        """Фильтр по данжам/рейдам + редактор аббревиатур. Галочка — показывать
        только сообщения с упоминанием; поле справа — аббревиатуры через запятую."""
        if getattr(self, "_dg_win", None) and self._dg_win.winfo_exists():
            self._dg_win.lift()
            return
        win = tk.Toplevel(self.root)
        self._dg_win = win
        win.title("Данжи и рейды")
        win.configure(bg=self.BG)
        win.attributes("-topmost", True)
        win.geometry(
            f"+{self.root.winfo_rootx() + 30}+{self.root.winfo_rooty() + 40}"
        )
        win.resizable(False, False)

        tk.Label(
            win, text="Галочка — показывать только про это. Справа — "
            "аббревиатуры через запятую (правятся).",
            bg=self.BG, fg="#888", font=self.ui_font, justify="left",
        ).pack(anchor="w", padx=12, pady=(10, 4))

        wrap = tk.Frame(win, bg=self.BG)
        wrap.pack(fill="both", expand=True, padx=(12, 4))
        canvas = tk.Canvas(wrap, bg=self.BG, highlightthickness=0,
                           width=470, height=460)
        vbar = tk.Scrollbar(wrap, command=canvas.yview)
        inner = tk.Frame(canvas, bg=self.BG)
        inner.bind("<Configure>",
                   lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.configure(yscrollcommand=vbar.set)
        vbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        win.bind("<MouseWheel>",
                 lambda e: canvas.yview_scroll(int(-e.delta / 120), "units"))

        selected = set(self.cfg.get("dungeon_filter") or [])
        dvars = {}

        def apply():
            self.cfg["dungeon_filter"] = [n for n, v in dvars.items() if v.get()]
            save_config(self.cfg)
            self._dg_key = None  # сброс кэша регэкспов
            self._update_dungeon_btn()
            self._rerender_all()

        def save_abbrs(name, entry):
            abbrs = [a.strip() for a in entry.get().split(",") if a.strip()]
            self.cfg["dungeons"][name] = abbrs
            save_config(self.cfg)
            self._dg_key = None
            self._rerender_all()

        def add_row(parent, name):
            row = tk.Frame(parent, bg=self.BG)
            row.pack(fill="x", pady=1)
            var = tk.BooleanVar(value=name in selected)
            dvars[name] = var
            tk.Checkbutton(
                row, text=name, variable=var, command=apply, bg=self.BG,
                fg="#ccc", activebackground=self.BG, activeforeground=self.FG,
                selectcolor="#26262e", font=self.ui_font, relief="flat",
                highlightthickness=0, anchor="w", width=22,
            ).pack(side="left")
            e = tk.Entry(
                row, bg="#1d1d24", fg="#9a9aa8", insertbackground=self.FG,
                relief="flat", font=self.ui_font,
            )
            e.insert(0, ", ".join(self.cfg["dungeons"].get(name, [])))
            e.pack(side="left", fill="x", expand=True, ipady=1, padx=(4, 8))
            e.bind("<Return>", lambda ev, n=name, w=e: save_abbrs(n, w))
            e.bind("<FocusOut>", lambda ev, n=name, w=e: save_abbrs(n, w))

        grouped = set()
        for title, names in DUNGEON_GROUPS:
            present = [n for n in names if n in self.cfg["dungeons"]]
            grouped.update(present)
            if not present:
                continue
            tk.Label(inner, text=title.upper(), bg=self.BG, fg="#e0b23f",
                     font=self.ui_font).pack(anchor="w", pady=(8, 2))
            for name in present:
                add_row(inner, name)
        extras = [n for n in self.cfg["dungeons"] if n not in grouped]
        if extras:
            tk.Label(inner, text="СВОИ", bg=self.BG, fg="#e0b23f",
                     font=self.ui_font).pack(anchor="w", pady=(8, 2))
            for name in sorted(extras):
                add_row(inner, name)

        # добавление своей записи
        addrow = tk.Frame(win, bg=self.BG)
        addrow.pack(fill="x", padx=12, pady=(6, 0))
        name_e = tk.Entry(addrow, bg="#1d1d24", fg=self.FG, width=20,
                          insertbackground=self.FG, relief="flat",
                          font=self.ui_font)
        name_e.pack(side="left", ipady=2)
        abbr_e = tk.Entry(addrow, bg="#1d1d24", fg=self.FG,
                          insertbackground=self.FG, relief="flat",
                          font=self.ui_font)
        abbr_e.pack(side="left", fill="x", expand=True, ipady=2, padx=(4, 4))

        def add_custom():
            name = name_e.get().strip()
            abbrs = [a.strip() for a in abbr_e.get().split(",") if a.strip()]
            if not name or not abbrs:
                return
            self.cfg["dungeons"][name] = abbrs
            save_config(self.cfg)
            self._dg_key = None
            win.destroy()
            self.open_dungeons()

        tk.Button(
            addrow, text="＋ Добавить", command=add_custom, bg="#26262e",
            fg=self.FG, activebackground="#33333d", activeforeground=self.FG,
            relief="flat", font=self.ui_font, padx=8,
        ).pack(side="left")
        tk.Label(
            win, text="слева — название, справа — аббревиатуры через запятую",
            bg=self.BG, fg="#555", font=self.ui_font,
        ).pack(anchor="w", padx=12)

        btns = tk.Frame(win, bg=self.BG)
        btns.pack(fill="x", padx=12, pady=(6, 10))

        def reset():
            for v in dvars.values():
                v.set(False)
            apply()

        tk.Button(
            btns, text="Сбросить фильтр", command=reset, bg="#26262e",
            fg=self.FG, activebackground="#33333d", activeforeground=self.FG,
            relief="flat", font=self.ui_font, padx=10,
        ).pack(side="left")
        tk.Button(
            btns, text="Готово", command=win.destroy, bg="#26262e",
            fg=self.FG, activebackground="#33333d", activeforeground=self.FG,
            relief="flat", font=self.ui_font, padx=12,
        ).pack(side="right")

    # ---------- вывод ----------

    def _nick_tag(self, w, nick):
        """Клик по нику -> в буфере '/w Ник ' для быстрого ответа."""
        tagname = "nk_" + re.sub(r"\W", "_", nick)
        if tagname not in w._nick_tags:
            w._nick_tags.add(tagname)
            w.tag_bind(tagname, "<Button-1>",
                       lambda e, n=nick: self._copy_whisper(n))
            w.tag_bind(tagname, "<Enter>",
                       lambda e: w.configure(cursor="hand2"))
            w.tag_bind(tagname, "<Leave>",
                       lambda e: w.configure(cursor="arrow"))
        return tagname

    def _copy_whisper(self, nick):
        cmd = f"/w {nick} "
        self.root.clipboard_clear()
        self.root.clipboard_append(cmd)
        self.set_status(f"скопировано: {cmd}— Ctrl+V в чат игры")

    def _append_to(self, w, chunks, entry=None):
        w.configure(state="normal")
        at_bottom = w.yview()[1] > 0.98
        # "end-1c": вставка перед финальным \n виджета, иначе индексы диапазона
        # тега уезжают и клик по сообщению не срабатывает
        self._insert_message(w, "end-1c", chunks, entry)
        w.configure(state="disabled")
        if at_bottom:
            w.see("end")

    def _insert_message(self, w, index, chunks, entry):
        w.mark_set("cb_ins", index)
        w.mark_gravity("cb_ins", "right")
        start = w.index("cb_ins")
        for chunk in chunks:
            text, tag = chunk[0], self._resolve_tag(w, chunk[1])
            nick = chunk[2] if len(chunk) > 2 else None
            tags = (tag, self._nick_tag(w, nick)) if nick else tag
            pos = 0
            if not nick:
                # {skull}/{rt8}/{череп} и прочие метки цели -> значки
                for m in RT_RE.finditer(text):
                    n = RT_ALIASES.get(m.group(1).lower())
                    if n is None:
                        continue
                    if m.start() > pos:
                        w.insert("cb_ins", text[pos:m.start()], tags)
                    w.image_create("cb_ins", image=self._rt_icon(n), padx=1)
                    pos = m.end()
            if pos < len(text):
                w.insert("cb_ins", text[pos:], tags)
        # клик по сообщению (кроме ника) переключает перевод <-> оригинал
        if entry and entry.get("kind") == "pair" and entry.get("uid"):
            mtag = f"m{entry['uid']}"
            w.tag_add(mtag, start, w.index("cb_ins"))
            if mtag not in w._msg_tags:
                w._msg_tags.add(mtag)
                w.tag_bind(
                    mtag, "<Button-1>",
                    lambda e, uid=entry["uid"], w=w: self._msg_click(w, e, uid),
                )
        w.mark_unset("cb_ins")

    def _msg_click(self, w, event, uid):
        idx = w.index(f"@{event.x},{event.y}")
        if any(t.startswith("nk_") for t in w.tag_names(idx)):
            return  # клик по нику — там копирование /w
        self._toggle_entry_source(uid)

    def _toggle_entry_source(self, uid):
        entry = next(
            (e for e in self.history
             if e.get("kind") == "pair" and e.get("uid") == uid), None)
        if not entry:
            return
        body = (entry.get("meta") or {}).get("body")
        if not body or not entry.get("orig"):
            return  # сообщение и так показано без перевода
        entry["show_source"] = not entry.get("show_source")
        mtag = f"m{uid}"
        for tcfg, tab in zip(self.cfg["tabs"], self.tabs):
            w = tab["text"]
            rng = w.tag_ranges(mtag)
            if not rng:
                continue
            w.configure(state="normal")
            start = w.index(rng[0])
            w.delete(rng[0], rng[-1])
            self._insert_message(w, start, self._entry_chunks(entry, tcfg), entry)
            w.configure(state="disabled")

    # ---------- actions ----------

    def pick_region(self):
        self._selector_active = True
        self.root.withdraw()

        def done(region):
            self._selector_active = False
            self.root.deiconify()
            self.root.after(100, self._reapply_frame)
            if region:
                l, t, r, b = region
                hwnd, title = top_window_at((l + r) // 2, (t + b) // 2)
                if hwnd and title:
                    # регион храним относительно клиентской области окна —
                    # захват будет работать даже при альт-табе и переносе окна
                    ox, oy = client_origin(hwnd)
                    self.cfg["window_title"] = title
                    self.cfg["region"] = [l - ox, t - oy, r - ox, b - oy]
                    self.set_status(f"окно: «{title}», область {r - l}×{b - t}")
                else:
                    self.cfg["window_title"] = None
                    self.cfg["region"] = region
                    self.set_status(f"область экрана: {r - l}×{b - t}")
                save_config(self.cfg)
                self.worker._hwnd = None
                self.worker._last_status = None
                self.worker.seen.clear()
                self.worker.recent.clear()

        # даём окну скрыться до скриншота-затемнения
        self.root.after(150, lambda: RegionSelector(self.root, done))

    SOURCE_NAMES = {"ocr": "OCR", "log": "CHAT", "addon": "ADDON"}

    def _apply_source(self):
        """Активен ровно один источник; пауза пользователя глушит все."""
        source = self.cfg.get("source", "ocr")
        workers = {
            "ocr": self.worker,
            "log": self.log_worker,
            "addon": self.bridge_worker,
        }
        for name, w in workers.items():
            if name == source and not self.user_paused:
                w._last_status = None
                w.pause_event.clear()
            else:
                w.pause_event.set()
        self.src_btn.configure(
            text=" " + self.SOURCE_NAMES.get(source, source)
        )
        self.pause_btn.configure(
            image=self.icons["play" if self.user_paused else "pause"]
        )
        if self.user_paused:
            self.set_status("на паузе")
        else:
            self.set_status({
                "ocr": "слежу за областью чата",
                "log": "читаю лог чата",
                "addon": "ищу пиксельный мост аддона",
            }.get(source, ""))

    def toggle_source(self):
        order = ["addon", "ocr", "log"]
        source = self.cfg.get("source", "ocr")
        nxt = order[(order.index(source) + 1) % 3] if source in order else "addon"
        if not self.set_source(nxt) and nxt == "log":
            self.set_source(order[(order.index(nxt) + 1) % 3])

    def open_channels(self):
        """Панель: какие каналы чата переводить."""
        if getattr(self, "_chan_win", None) and self._chan_win.winfo_exists():
            self._chan_win.lift()
            return
        win = tk.Toplevel(self.root)
        self._chan_win = win
        win.title("Каналы")
        win.configure(bg=self.BG)
        win.attributes("-topmost", True)
        win.geometry(
            f"+{self.root.winfo_rootx() + 30}+{self.root.winfo_rooty() + 60}"
        )
        win.resizable(False, False)

        tk.Label(
            win, text="Переводить каналы:", bg=self.BG, fg="#888",
            font=self.ui_font,
        ).pack(anchor="w", padx=12, pady=(10, 4))

        chan_vars, custom_vars = {}, {}

        def save():
            for key, var in chan_vars.items():
                self.cfg["channels"][key] = bool(var.get())
            for key, var in custom_vars.items():
                self.cfg["custom_channels"][key] = bool(var.get())
            save_config(self.cfg)

        def checkbox(parent, text, var, color, indent=12, command=None):
            tk.Checkbutton(
                parent, text=text, variable=var, command=command or save,
                bg=self.BG, fg=color, activebackground=self.BG,
                activeforeground=color, selectcolor="#26262e",
                font=self.ui_font, relief="flat", highlightthickness=0,
                anchor="w",
            ).pack(fill="x", padx=(indent, 12), pady=1)

        for key, label in CHANNEL_TYPES:
            var = tk.BooleanVar(value=self.cfg["channels"].get(key, True))
            chan_vars[key] = var
            checkbox(win, label, var, self.cfg["chat_colors"].get(key, self.FG))
            if key == "channel":
                # конкретные каналы, которые уже встречались (Общий, Layer...)
                chan_color = self.cfg["chat_colors"].get("channel", self.FG)
                for name in sorted(self.cfg["custom_channels"]):
                    cvar = tk.BooleanVar(value=self.cfg["custom_channels"][name])
                    custom_vars[name] = cvar
                    checkbox(win, name, cvar, chan_color, indent=32)
                if not self.cfg["custom_channels"]:
                    tk.Label(
                        win, text="(конкретные каналы появятся здесь\n"
                        "после первого сообщения в них)",
                        bg=self.BG, fg="#666", font=self.ui_font, justify="left",
                    ).pack(anchor="w", padx=32)

        tk.Frame(win, bg="#26262e", height=1).pack(fill="x", padx=12, pady=(6, 4))
        rw_var = tk.BooleanVar(value=bool(self.cfg.get("russian_whisper", True)))

        def save_rw():
            self.cfg["russian_whisper"] = bool(rw_var.get())
            save_config(self.cfg)

        checkbox(win, "Русский шёпот — показывать без перевода", rw_var,
                 self.cfg["chat_colors"].get("whisper", self.FG), command=save_rw)

        tk.Button(
            win, text="Готово", command=win.destroy, bg="#26262e", fg=self.FG,
            activebackground="#33333d", activeforeground=self.FG,
            relief="flat", font=self.ui_font, padx=12,
        ).pack(pady=(8, 10))

    def toggle_pause(self):
        self.user_paused = not self.user_paused
        self._apply_source()

    def clear_log(self):
        self.history.clear()
        for tab in self.tabs:
            tab["text"].configure(state="normal")
            tab["text"].delete("1.0", "end")
            tab["text"].configure(state="disabled")

    def translate_outgoing(self, event=None):
        message = self.entry.get().strip()
        if not message:
            return
        # подсказка позиции моста от аддона: /cbpos X Y CELL COLS ROWS
        m = re.fullmatch(
            r"/cbpos\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)", message
        )
        if m:
            self.entry.delete(0, "end")
            x, y, cell, cols, rows = map(int, m.groups())
            self.cfg["bridge_hint"] = [x, y, cell, cols, rows]
            save_config(self.cfg)
            self.bridge_worker._anchor = None
            self.bridge_worker.last_seq = None
            self.set_status(f"позиция моста принята: {x},{y} {cols}×{rows}")
            return
        self.entry.delete(0, "end")
        self.set_status("перевожу…")

        def work():
            try:
                result = make_translator(
                    self.cfg, self.cfg["outgoing_target"]
                ).translate(message)
                self.q.put(("outgoing", message, result))
            except Exception as e:
                self.q.put(("status", f"перевод недоступен: {e}"))

        threading.Thread(target=work, daemon=True).start()

    def _resolve_tag(self, w, tag):
        """type:* теги созданы заранее; color:#hex создаём по мере появления."""
        if tag.startswith("color:") and tag not in w._dyn_tags:
            w.tag_configure(tag, foreground=tag.split(":", 1)[1])
            w._dyn_tags.add(tag)
        return tag

    def _drain_queue(self):
        try:
            while True:
                item = self.q.get_nowait()
                kind = item[0]
                if kind == "pair":
                    orig, segments = item[1], item[2]
                    meta = item[3] if len(item) > 3 else None
                    parts = [orig] + [c[0] for c in segments]
                    if meta:
                        parts.append(meta.get("body", ""))
                        parts.extend((meta.get("translations") or {}).values())
                    plain = " ".join(parts).lower()
                    self._uid_seq = getattr(self, "_uid_seq", 0) + 1
                    entry = {"kind": "pair", "orig": orig, "segments": segments,
                             "meta": meta, "plain": plain, "uid": self._uid_seq}
                    self.history.append(entry)
                    if self._entry_visible(entry):
                        for tcfg, tab in zip(self.cfg["tabs"], self.tabs):
                            if tab_matches(tcfg, meta):
                                self._append_to(
                                    tab["text"],
                                    self._entry_chunks(entry, tcfg), entry)
                elif kind == "outgoing":
                    orig, trans = item[1], item[2]
                    self.root.clipboard_clear()
                    self.root.clipboard_append(trans)
                    entry = {"kind": "out", "orig": orig, "trans": trans,
                             "plain": ""}
                    self.history.append(entry)
                    for tab in self.tabs:
                        self._append_to(tab["text"], self._entry_chunks(entry))
                    self.set_status("скопировано — Ctrl+V в игре")
                elif kind == "status":
                    self.set_status(item[1])
                elif kind == "error":
                    entry = {"kind": "err", "text": item[1], "plain": ""}
                    self.history.append(entry)
                    for tab in self.tabs:
                        self._append_to(tab["text"], self._entry_chunks(entry))
        except queue.Empty:
            pass
        self.root.after(200, self._drain_queue)

    def close(self):
        self.worker.stop_event.set()
        self.log_worker.stop_event.set()
        self.bridge_worker.stop_event.set()
        save_config(self.cfg)
        self.root.destroy()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    OverlayApp().run()
