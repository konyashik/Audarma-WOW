# -*- coding: utf-8 -*-
"""
macOS-бэкенд Audarma: захват окна игры, OCR (Apple Vision), поиск/состояние
окон, глобальный хоткей и запрос разрешений. Активен только на macOS.

Зависимости (ставятся на Mac): pyobjc-framework-Quartz, pyobjc-framework-Vision,
pyobjc-framework-Cocoa. На Windows модуль не импортируется.

Внимание: код написан по документации Apple/pyobjc и требует проверки на
реальном Mac (в первую очередь — разрешения Screen Recording и Accessibility).
"""

import io
import logging

log = logging.getLogger("wowtr")

# WoW-процессы на Mac
GAME_PROCS = ("world of warcraft", "wow")


# ---------- окна: поиск и состояние ----------

def _window_list():
    from Quartz import (
        CGWindowListCopyWindowInfo, kCGWindowListOptionOnScreenOnly,
        kCGNullWindowID)
    return CGWindowListCopyWindowInfo(
        kCGWindowListOptionOnScreenOnly | 0, kCGNullWindowID) or []


def _proc_name(info):
    return str(info.get("kCGWindowOwnerName", "")).lower()


def find_game_window(title_hint=None):
    """ID окна WoW (kCGWindowNumber) или None."""
    for info in _window_list():
        name = _proc_name(info)
        if any(p in name for p in GAME_PROCS):
            return int(info.get("kCGWindowNumber", 0)) or None
    return None


def _window_info(win_id):
    from Quartz import (
        CGWindowListCopyWindowInfo, kCGWindowListOptionIncludingWindow,
        kCGNullWindowID)
    lst = CGWindowListCopyWindowInfo(
        kCGWindowListOptionIncludingWindow, win_id) or []
    return lst[0] if lst else None


def window_exists(win_id):
    return win_id and _window_info(win_id) is not None


def window_minimized(win_id):
    info = _window_info(win_id)
    if not info:
        return True
    # свёрнутое/скрытое окно уходит с onscreen-списка -> считаем свёрнутым
    return not bool(info.get("kCGWindowIsOnscreen", False))


def game_is_frontmost(win_id):
    """Активно ли окно игры (или само приложение Audarma) на переднем плане."""
    from AppKit import NSWorkspace
    app = NSWorkspace.sharedWorkspace().frontmostApplication()
    if not app:
        return False
    name = (app.localizedName() or "").lower()
    if name in ("audarma",):
        return True
    return any(p in name for p in GAME_PROCS)


def app_is_frontmost():
    from AppKit import NSWorkspace
    app = NSWorkspace.sharedWorkspace().frontmostApplication()
    return bool(app and (app.localizedName() or "").lower() == "audarma")


def client_origin(win_id):
    info = _window_info(win_id)
    if not info:
        return 0, 0
    b = info.get("kCGWindowBounds", {})
    return int(b.get("X", 0)), int(b.get("Y", 0))


# ---------- захват окна ----------

def capture_window(win_id):
    """Снимок окна как PIL.Image (RGB) или None."""
    from Quartz import (
        CGWindowListCreateImage, CGRectNull,
        kCGWindowListOptionIncludingWindow, kCGWindowImageBoundsIgnoreFraming)
    from PIL import Image
    img = CGWindowListCreateImage(
        CGRectNull, kCGWindowListOptionIncludingWindow, win_id,
        kCGWindowImageBoundsIgnoreFraming)
    if img is None:
        return None
    return _cgimage_to_pil(img)


def _cgimage_to_pil(cg):
    from Quartz import (
        CGImageGetWidth, CGImageGetHeight, CGColorSpaceCreateDeviceRGB,
        CGBitmapContextCreate, CGContextDrawImage, CGRectMake,
        CGBitmapContextGetData, kCGImageAlphaPremultipliedLast)
    from PIL import Image
    import ctypes

    w, h = CGImageGetWidth(cg), CGImageGetHeight(cg)
    cs = CGColorSpaceCreateDeviceRGB()
    ctx = CGBitmapContextCreate(
        None, w, h, 8, w * 4, cs, kCGImageAlphaPremultipliedLast)
    CGContextDrawImage(ctx, CGRectMake(0, 0, w, h), cg)
    ptr = CGBitmapContextGetData(ctx)
    buf = (ctypes.c_ubyte * (w * h * 4)).from_address(int(ptr))
    return Image.frombuffer("RGBA", (w, h), bytes(buf), "raw", "RGBA", 0, 1
                            ).convert("RGB")


def screen_grab(l, t, r, b):
    """Снимок области экрана (для OCR-режима) как PIL.Image."""
    from Quartz import (
        CGWindowListCreateImage, CGRectMake,
        kCGWindowListOptionOnScreenOnly, kCGNullWindowID,
        kCGWindowImageDefault)
    rect = CGRectMake(l, t, max(1, r - l), max(1, b - t))
    img = CGWindowListCreateImage(
        rect, kCGWindowListOptionOnScreenOnly, kCGNullWindowID,
        kCGWindowImageDefault)
    return _cgimage_to_pil(img) if img else None


# ---------- OCR через Apple Vision ----------

class MacOcr:
    """Распознавание текста средствами Vision (VNRecognizeTextRequest)."""

    def __init__(self, lang_tag="en-US"):
        self.lang = lang_tag
        self.max_dim = 4096  # у Vision нет жёсткого лимита; для совместимости

    def recognize_sync(self, pil_image):
        """[{'text':..., 'words':[(text,(x,y,w,h)),...]}]. Vision не даёт
        по-словных рамок дёшево -> цвет ника не сэмплируем (words пуст)."""
        import Vision
        import Quartz
        from Foundation import NSData

        buf = io.BytesIO()
        pil_image.convert("RGB").save(buf, "PNG")
        data = NSData.dataWithBytes_length_(buf.getvalue(), len(buf.getvalue()))
        src = Quartz.CGImageSourceCreateWithData(data, None)
        if not src:
            return []
        cg = Quartz.CGImageSourceCreateImageAtIndex(src, 0, None)

        results = []
        req = Vision.VNRecognizeTextRequest.alloc().init()
        req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        try:
            req.setRecognitionLanguages_([self.lang, "ru-RU", "en-US"])
        except Exception:
            pass
        handler = Vision.VNImageRequestHandler.alloc(
            ).initWithCGImage_options_(cg, None)
        ok = handler.performRequests_error_([req], None)
        if not ok:
            return []
        for obs in (req.results() or []):
            cand = obs.topCandidates_(1)
            if cand and len(cand):
                results.append({"text": str(cand[0].string()), "words": []})
        return results


# ---------- глобальный хоткей (Ctrl+Alt+T) ----------

class MacHotkey:
    """Ctrl+Option+T через Carbon RegisterEventHotKey."""

    def __init__(self, callback):
        self.callback = callback
        self._ref = None
        self._handler = None

    def register(self):
        try:
            import Quartz
            import Carbon
        except Exception as e:
            log.info("Mac hotkey недоступен: %s", e)
            return False
        # реализация через Carbon RegisterEventHotKey; на практике надёжнее
        # pynput — если Carbon-путь не заведётся, используем его
        try:
            from pynput import keyboard

            def on_activate():
                self.callback()

            # Ctrl+Alt+T (Alt == Option на Mac)
            self._listener = keyboard.GlobalHotKeys(
                {"<ctrl>+<alt>+t": on_activate})
            self._listener.start()
            return True
        except Exception as e:
            log.info("Mac hotkey (pynput) не запущен: %s", e)
            return False

    def unregister(self):
        listener = getattr(self, "_listener", None)
        if listener:
            try:
                listener.stop()
            except Exception:
                pass


# ---------- разрешения ----------

def has_screen_recording():
    """Есть ли разрешение Screen Recording (нужно для захвата/OCR)."""
    try:
        from Quartz import CGPreflightScreenCaptureAccess
        return bool(CGPreflightScreenCaptureAccess())
    except Exception:
        return True  # старые macOS без этого API — считаем доступным


def request_screen_recording():
    """Запросить разрешение Screen Recording (покажет системный диалог)."""
    try:
        from Quartz import CGRequestScreenCaptureAccess
        return bool(CGRequestScreenCaptureAccess())
    except Exception:
        return True


def has_accessibility():
    """Есть ли Accessibility (нужно для глобального хоткея)."""
    try:
        from ApplicationServices import AXIsProcessTrusted
        return bool(AXIsProcessTrusted())
    except Exception:
        return True


def request_accessibility():
    """Открыть системный диалог/настройки для Accessibility."""
    try:
        from ApplicationServices import (
            AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt)
        return bool(AXIsProcessTrustedWithOptions(
            {kAXTrustedCheckOptionPrompt: True}))
    except Exception:
        return False


def open_privacy_settings(anchor="ScreenCapture"):
    """Открыть нужную вкладку System Settings → Privacy & Security."""
    import subprocess
    url = ("x-apple.systempreferences:com.apple.preference.security"
           f"?Privacy_{anchor}")
    try:
        subprocess.Popen(["open", url])
    except Exception:
        pass
