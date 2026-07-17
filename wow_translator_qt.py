# -*- coding: utf-8 -*-
"""
WoW Chat Translator — Qt-версия оверлея (PySide6).

UI-слой поверх ядра из wow_translator.py: воркеры (аддон-мост / OCR / лог),
переводчики (Google / DeepL / Gemini), протокол и каталоги переиспользуются
как есть. Главный выигрыш Qt: честная попиксельная прозрачность — фон может
быть полупрозрачным, а текст остаётся чётким.
"""

import io
import os
import queue
import re
import threading

os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")

import wow_translator as core

from PySide6.QtCore import (
    Qt, QTimer, QUrl, QPoint, QRect, QSize, QEvent, QPropertyAnimation,
)
from PySide6.QtGui import (
    QAction, QColor, QFont, QGuiApplication, QIcon, QPixmap, QTextDocument,
    QCursor,
)
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QDialog, QFrame, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QPushButton, QRadioButton, QRubberBand,
    QScrollArea, QSizeGrip, QSlider, QSpinBox, QStackedWidget, QTextBrowser,
    QToolButton, QVBoxLayout, QWidget,
)

BG = "#141419"
PANEL = "#26262e"
PANEL_HL = "#33333d"
FIELD = "#1d1d24"
FG = "#e8e8ee"
ACCENT = "#4a5db0"

APP_QSS = f"""
QWidget {{ color: {FG}; font-family: 'Segoe UI'; font-size: 9pt; }}
QDialog {{ background: {BG}; }}
QPushButton {{
    background: {PANEL}; border: none; border-radius: 4px;
    padding: 4px 10px; color: {FG};
}}
QPushButton:hover {{ background: {PANEL_HL}; }}
QPushButton:pressed {{ background: {FIELD}; }}
QToolButton {{ background: {PANEL}; border: none; border-radius: 4px; padding: 4px; }}
QToolButton:hover {{ background: {PANEL_HL}; }}
QToolButton:pressed {{ background: {FIELD}; }}
QToolButton:checked {{ background: {ACCENT}; }}
QToolButton:checked:hover {{ background: #5a6dc0; }}
QToolButton[ghostmode="1"] {{ background: #35507a; }}
QToolButton[ghostmode="2"] {{ background: {ACCENT}; }}
QLineEdit, QSpinBox {{
    background: {FIELD}; border: none; border-radius: 3px;
    padding: 4px 6px; color: {FG}; selection-background-color: {ACCENT};
}}
QCheckBox, QRadioButton {{ color: #ccc; spacing: 6px; }}
QCheckBox::indicator, QRadioButton::indicator {{ width: 13px; height: 13px; }}
QSlider::groove:horizontal {{ height: 4px; background: {PANEL}; border-radius: 2px; }}
QSlider::handle:horizontal {{
    width: 12px; margin: -5px 0; border-radius: 6px; background: #8a93c4;
}}
QScrollBar:vertical {{ background: transparent; width: 6px; margin: 3px 0 3px 0; }}
QScrollBar::handle:vertical {{ background: #3a3a46; border-radius: 2px; min-height: 24px; }}
QScrollBar::handle:vertical:hover {{ background: #4a4a5a; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QToolTip {{ background: {PANEL}; color: {FG}; border: 1px solid #3a3a46; }}
"""


def pil_pixmap(img):
    buf = io.BytesIO()
    img.save(buf, "PNG")
    pm = QPixmap()
    pm.loadFromData(buf.getvalue())
    return pm


def esc(text):
    return (text.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def blend(hex_color, base="#141419", k=0.30):
    """Смесь цвета с фоном: приглушённая подложка для бейджа подсветки."""
    c = QColor(hex_color)
    b = QColor(base)
    return QColor(
        int(c.red() * k + b.red() * (1 - k)),
        int(c.green() * k + b.green() * (1 - k)),
        int(c.blue() * k + b.blue() * (1 - k)),
    ).name()


class MessageView(QTextBrowser):
    """Лента сообщений одной вкладки. Рендер — HTML."""

    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.setOpenLinks(False)
        self.setFrameShape(QFrame.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.viewport().setAutoFillBackground(False)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setMouseTracking(True)
        # без выделения текста мышью — клик = перевод, а не выделение глифов
        self.setTextInteractionFlags(Qt.NoTextInteraction)
        self.document().setDocumentMargin(8)
        self._load_rt_icons()
        self.verticalScrollBar().valueChanged.connect(
            lambda _: owner._scroll_changed(self))

    def _href_at(self, pos):
        """Ссылка точно под курсором (ник/канал — точечные цели)."""
        return self.anchorAt(pos)

    @staticmethod
    def _block_uid(block):
        if not block.isValid():
            return None
        it = block.begin()
        while not it.atEnd():
            href = it.fragment().charFormat().anchorHref()
            if href.startswith("m:"):
                return href
            it += 1
        return None

    def _msg_href_in_row(self, pos):
        """m:uid сообщения под курсором — по всей ширине и высоте блока,
        включая вертикальные отступы (ищем в ближайших блоках)."""
        cur = self.cursorForPosition(pos)
        block = cur.block()
        return (self._block_uid(block)
                or self._block_uid(block.previous())
                or self._block_uid(block.next()))

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and not (
                QApplication.keyboardModifiers() & Qt.AltModifier):
            href = self._href_at(e.pos())
            if href.startswith(("nk:", "c:")):
                self.owner.on_anchor(QUrl(href))
                return
            row = self._msg_href_in_row(e.pos())
            if row:
                self.owner.on_anchor(QUrl(row))
                return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        # рука над кликабельным (ник/канал/любая строка сообщения)
        over = bool(self._href_at(e.pos()) or self._msg_href_in_row(e.pos()))
        self.viewport().setCursor(Qt.PointingHandCursor if over
                                  else Qt.ArrowCursor)
        super().mouseMoveEvent(e)

    def paintEvent(self, e):
        # скруглённая подсветка выбранного сообщения — под текстом
        from PySide6.QtGui import QPainter, QColor
        from PySide6.QtCore import QRectF
        uid = getattr(self.owner, "_focus_uid", None)
        if uid is not None:
            doc = self.document()
            block = doc.firstBlock()
            target = f"m:{uid}"
            while block.isValid():
                if MessageView._block_uid(block) == target:
                    r = doc.documentLayout().blockBoundingRect(block)
                    off = self.verticalScrollBar().value()
                    vw = self.viewport().width()
                    # r даёт габариты ТЕКСТА (left=documentMargin=8, height без
                    # margin). Расширяем наружу: отступ 5px слева/справа,
                    # 4px сверху/снизу (заходит в межстрочный зазор 8px).
                    rect = QRectF(3, r.top() - off - 4, vw - 14, r.height() + 8)
                    p = QPainter(self.viewport())
                    p.setRenderHint(QPainter.Antialiasing)
                    p.setBrush(QColor(0x2b, 0x33, 0x50, 235))
                    p.setPen(Qt.NoPen)
                    p.drawRoundedRect(rect, 8, 8)
                    p.end()
                    break
                block = block.next()
        super().paintEvent(e)

    def _load_rt_icons(self):
        px = max(12, int(self.owner.cfg.get("font_size", 11) * 1.6))
        for n in range(1, 9):
            self.document().addResource(
                QTextDocument.ImageResource, QUrl(f"rt:{n}"),
                pil_pixmap(core.draw_rt_icon(n, px)))

    def refresh_icons(self):
        self._load_rt_icons()

    def at_bottom(self):
        sb = self.verticalScrollBar()
        return sb.value() >= sb.maximum() - 8

    def append_html(self, html):
        from PySide6.QtGui import QTextBlockFormat
        follow = self.owner.autoscroll
        cur = self.textCursor()
        cur.movePosition(cur.MoveOperation.End)
        if not self.document().isEmpty():
            # каждое сообщение — свой блок; иначе Qt склеивает соседние
            # <div> при потоковой вставке в одну строку
            cur.insertBlock(QTextBlockFormat())
        cur.insertHtml(html)
        if follow:
            self.verticalScrollBar().setValue(self.verticalScrollBar().maximum())

    def set_all(self, html, keep_scroll=False):
        sb = self.verticalScrollBar()
        old = sb.value()
        follow = self.at_bottom()
        self.setHtml(html)
        sb.setValue(sb.maximum() if (follow and not keep_scroll) else min(old, sb.maximum()))


class RegionSelector(QWidget):
    """Полноэкранное затемнение для выбора области чата (OCR)."""

    def __init__(self, on_done):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.Tool)
        self.on_done = on_done
        geo = QRect()
        for s in QGuiApplication.screens():
            geo = geo.united(s.geometry())
        self.setGeometry(geo)
        self.setWindowOpacity(0.35)
        self.setStyleSheet("background:#000;")
        self.setCursor(Qt.CrossCursor)
        self.band = QRubberBand(QRubberBand.Rectangle, self)
        self.origin = None
        lbl = QLabel("Выдели рамкой область чата.  Esc — отмена", self)
        lbl.setStyleSheet("color:#fff; font-size:14pt; background:transparent;")
        lbl.adjustSize()
        lbl.move(geo.width() // 2 - lbl.width() // 2, 40)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.close()
            self.on_done(None)

    def mousePressEvent(self, e):
        self.origin = e.position().toPoint()
        self.band.setGeometry(QRect(self.origin, QSize()))
        self.band.show()

    def mouseMoveEvent(self, e):
        if self.origin:
            self.band.setGeometry(
                QRect(self.origin, e.position().toPoint()).normalized())

    def mouseReleaseEvent(self, e):
        if not self.origin:
            return
        rect = QRect(self.origin, e.position().toPoint()).normalized()
        # экранные координаты (物理 пиксели): geometry + devicePixelRatio
        dpr = self.devicePixelRatio()
        gx, gy = self.geometry().x(), self.geometry().y()
        region = [int((gx + rect.left()) * dpr), int((gy + rect.top()) * dpr),
                  int((gx + rect.right()) * dpr), int((gy + rect.bottom()) * dpr)]
        self.close()
        if rect.width() > 20 and rect.height() > 20:
            self.on_done(region)
        else:
            self.on_done(None)


class Overlay(QWidget):
    SOURCE_NAMES = {"ocr": "OCR", "log": "CHAT", "addon": "ADDON"}

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setWindowTitle("Audarma")
        self.cfg = core.load_config()
        core.setup_logging(bool(self.cfg.get("debug")))
        import sys as _sys
        _sys.excepthook = lambda *a: core.log.error(
            "необработанное исключение", exc_info=a)
        core.log.info("Qt UI, source=%s translator=%s",
                      self.cfg.get("source"), self.cfg.get("translator"))
        self.q = queue.Queue()
        self.history = []
        self._uid_seq = 0
        self.user_paused = False
        self.autoscroll = True
        self._scroll_guard = False
        self._focus_uid = None
        self._scroll_uid = None
        self.search_visible = False
        self._drag_pos = None
        self._pin_hidden = False
        self._pin_hwnd = None
        self._dg_key = None
        self._dg_pats = []
        self.status_text = ""

        self._build_icons()
        self._build_ui()
        self._restore_geometry()
        self._apply_ghost()
        self._geo_timer = QTimer(self, singleShot=True, interval=800,
                                 timeout=self._save_geometry)

        self.worker = core.CaptureWorker(self.cfg, self.q)
        self.worker.start()
        self.log_worker = core.LogTailWorker(self.cfg, self.q)
        self.log_worker.start()
        self.bridge_worker = core.AddonBridgeWorker(self.cfg, self.q)
        self.bridge_worker.start()
        self._apply_source()

        self._build_tray()

        self.drain_timer = QTimer(self, interval=200, timeout=self._drain)
        self.drain_timer.start()
        self.pin_timer = QTimer(self, interval=400, timeout=self._pin_tick)
        self.pin_timer.start()
        core.gemini_restore_usage(self.cfg)
        self.limits_timer = QTimer(self, interval=2000,
                                   timeout=self._update_limits)
        self.limits_timer.start()
        self._limits_save = 0
        self._hover_in = None
        self.hover_timer = QTimer(self, interval=200, timeout=self._hover_tick)
        self.hover_timer.start()
        self._alt_drag = None
        QApplication.instance().installEventFilter(self)
        self._hotkey_id = 1
        self._register_hotkey()
        self._chat_hidden = False
        self._base_opacity = 1.0
        self.idle_timer = QTimer(self, singleShot=True, interval=60000,
                                 timeout=self._idle_hide)
        if core.IS_MAC:
            QTimer.singleShot(600, self._check_mac_permissions)
        if not self.cfg.get("wizard_done", False):
            QTimer.singleShot(400, self.open_wizard)
        QTimer.singleShot(2500, self._check_update_async)

    def _check_mac_permissions(self):
        """Запрос разрешений macOS: захват экрана и доступ для хоткея."""
        import wow_translator_mac as mac
        from PySide6.QtWidgets import QMessageBox
        if not mac.has_screen_recording():
            mac.request_screen_recording()
            box = QMessageBox(self)
            box.setWindowTitle("Разрешение: запись экрана")
            box.setText(
                "Audarma нужно разрешение «Запись экрана», чтобы читать чат "
                "из окна игры.\n\nSystem Settings → Privacy & Security → "
                "Screen Recording → включи Audarma, затем перезапусти "
                "приложение.")
            box.setStyleSheet(self.styleSheet() + "QMessageBox{background:#141419}")
            b = box.addButton("Открыть настройки", QMessageBox.AcceptRole)
            box.addButton("Позже", QMessageBox.RejectRole)
            box.exec()
            if box.clickedButton() is b:
                mac.open_privacy_settings("ScreenCapture")
        if (self.cfg.get("clipboard_hotkey", True)
                and not mac.has_accessibility()):
            mac.request_accessibility()  # покажет системный запрос

    def open_wizard(self):
        from wow_translator_qt_wizard import Wizard
        Wizard(self).exec()

    def _check_update_async(self):
        def work():
            info = core.check_update()
            if info:
                self.q.put(("update", info))
        threading.Thread(target=work, daemon=True).start()

    def _show_update(self, info):
        from PySide6.QtWidgets import QMessageBox
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtCore import QUrl
        if info["version"] == self.cfg.get("skip_update_version"):
            return
        box = QMessageBox(self)
        box.setWindowTitle("Обновление Audarma")
        box.setText(f"Доступна новая версия {info['version']}.\n"
                    f"Установлена {core.APP_VERSION}.")
        box.setStyleSheet(self.styleSheet() + "QMessageBox{background:#141419;}")
        dl = box.addButton("Скачать", QMessageBox.AcceptRole)
        box.addButton("Позже", QMessageBox.RejectRole)
        skip = box.addButton("Пропустить эту версию", QMessageBox.DestructiveRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked is dl:
            QDesktopServices.openUrl(QUrl(info.get("asset") or info["url"]))
        elif clicked is skip:
            self.cfg["skip_update_version"] = info["version"]
            core.save_config(self.cfg)

    # ---------- гашение чата по бездействию ----------

    def _note_activity(self):
        """Новое сообщение в активной вкладке или наведение мыши."""
        if not self.cfg.get("idle_hide", False):
            return
        self._show_chat()
        self.idle_timer.start()

    def _show_chat(self):
        if self._chat_hidden:
            self._chat_hidden = False
            self._fade_to(self._base_opacity)

    def _idle_hide(self):
        if (self.cfg.get("idle_hide", False) and not self._chat_hidden
                and not self._hover_in):
            self._chat_hidden = True
            self._fade_to(0.0)

    def _fade_to(self, target):
        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade.setDuration(500)
        self._fade.setStartValue(self.windowOpacity())
        self._fade.setEndValue(target)
        self._fade.start()

    def _register_hotkey(self):
        """Глобальный хоткей: перевести буфер обмена и положить обратно."""
        on = self.cfg.get("clipboard_hotkey", True)
        hk = self.cfg.get("hotkey")
        label = core.hotkey_label(hk)
        if core.IS_MAC:
            old = getattr(self, "_mac_hotkey", None)
            if old:
                old.unregister()
                self._mac_hotkey = None
            if on:
                import wow_translator_mac as mac
                combo = core.mac_hotkey_string(hk)
                self._mac_hotkey = mac.MacHotkey(
                    lambda: self.q.put(("hotkey", None)), combo)
                ok = self._mac_hotkey.register()
                core.log.info("Mac хоткей %s: %s", label,
                              "ок" if ok else "нужен доступ Accessibility")
            return
        try:
            hwnd = int(self.winId())
            core.user32.UnregisterHotKey(hwnd, self._hotkey_id)
            if on:
                mods, vk = core.win_hotkey_parts(hk)
                MOD_NOREPEAT = 0x4000
                ok = core.user32.RegisterHotKey(
                    hwnd, self._hotkey_id, mods | MOD_NOREPEAT, vk)
                core.log.info("глобальный хоткей %s: %s", label,
                              "ок" if ok else "занят другим приложением")
        except Exception as e:
            core.log.warning("хоткей не зарегистрирован: %s", e)

    def nativeEvent(self, eventType, message):
        if not core.IS_WIN:
            return False, 0
        from ctypes import wintypes
        if eventType == "windows_generic_MSG":
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == 0x0312 and msg.wParam == self._hotkey_id:
                self._translate_clipboard()
        return False, 0

    def _translate_clipboard(self):
        text = QGuiApplication.clipboard().text()
        if not text.strip():
            self.set_status("буфер пуст — сначала скопируй текст (Ctrl+C)")
            return
        self.set_status("перевожу буфер…")

        def work():
            res, target = core.translate_text(self.cfg, text)
            if res:
                self.q.put(("clip_done", res, target))
            else:
                self.q.put(("status", "нечего переводить в буфере"))

        threading.Thread(target=work, daemon=True).start()

    def eventFilter(self, obj, ev):
        """Alt + левая кнопка в любом месте окна — перетаскивание."""
        try:
            if (ev.type() == QEvent.MouseButtonPress
                    and ev.button() == Qt.LeftButton
                    and QApplication.keyboardModifiers() & Qt.AltModifier
                    and isinstance(obj, QWidget) and obj.window() is self):
                self._alt_drag = ev.globalPosition().toPoint() - self.pos()
                return True
            if ev.type() == QEvent.MouseMove and self._alt_drag is not None:
                self.move(ev.globalPosition().toPoint() - self._alt_drag)
                return True
            if (ev.type() == QEvent.MouseButtonRelease
                    and self._alt_drag is not None):
                self._alt_drag = None
                return True
        except (AttributeError, RuntimeError):
            pass
        return False

    def _chrome_widgets(self):
        # панель, вкладки, поле ответа — прячутся вместе, остаётся чат.
        # у всех зарезервировано место (RetainSizeWhenHidden) — лента не прыгает
        return [self.bar_wrap, self.tabbar_wrap, self.reply_wrap]

    def _hover_tick(self):
        """Панель/вкладки/ввод видны только когда мышь над окном."""
        if not self.cfg.get("autohide_bar", True):
            for x in self._chrome_widgets():
                if not x.isVisible():
                    x.show()
            self._set_scrollbar_visible(True)
            self._hover_in = None
            return
        inside = (self.isVisible()
                  and self.frameGeometry().contains(QCursor.pos()))
        if inside != self._hover_in:
            self._hover_in = inside
            for x in self._chrome_widgets():
                x.setVisible(inside)
            # ползунок прячем только визуально (место зарезервировано —
            # ширина не меняется, контент не дёргается)
            self._set_scrollbar_visible(inside)
        if inside:  # мышь на окне — держим чат живым
            self._note_activity()

    def _set_scrollbar_visible(self, visible):
        # ползунок виден/прозрачен через цвет, а не через политику показа
        handle = "#3a3a46" if visible else "transparent"
        hover = "#4a4a5a" if visible else "transparent"
        css = (f"QScrollBar::handle:vertical{{background:{handle};"
               "border-radius:2px;min-height:24px;}"
               f"QScrollBar::handle:vertical:hover{{background:{hover};}}")
        for v in self.views:
            v.verticalScrollBar().setStyleSheet(css)

    def _gemini_in_use(self):
        if not (self.cfg.get("gemini_api_keys")
                or self.cfg.get("gemini_api_key", "").strip()):
            return False
        if self.cfg.get("translator") == "gemini":
            return True
        return any(t.get("translator") == "gemini"
                   for t in self.cfg.get("tabs", []))

    def _update_limits(self):
        if not self._gemini_in_use():
            self.limit_lbl.setText("")
            return
        nk = max(1, len(self.cfg.get("gemini_api_keys") or []))
        rpm, day, cooldown = core.gemini_stats()
        if cooldown > 0:
            self.limit_lbl.setText(f"G ⏳{int(cooldown)}с")
            self.limit_lbl.setStyleSheet(
                "color:#e05555; background:transparent; padding-right:2px;")
        else:
            suffix = f" ×{nk}" if nk > 1 else ""
            self.limit_lbl.setText(
                f"G {rpm}/{15 * nk} · {day}/{1500 * nk}{suffix}")
            warn = rpm >= 12 * nk or day >= 1300 * nk
            self.limit_lbl.setStyleSheet(
                f"color:{'#e0b23f' if warn else '#888'};"
                "background:transparent; padding-right:2px;")
        self._limits_save += 1
        if self._limits_save >= 15:  # раз в ~30 секунд — в конфиг
            self._limits_save = 0
            core.gemini_store_usage(self.cfg)
            core.save_config(self.cfg)

    def _build_tray(self):
        """Иконка в трее — спасательный круг: окно всегда можно вернуть."""
        from PySide6.QtWidgets import QSystemTrayIcon, QMenu
        icon = QIcon(pil_pixmap(core.draw_rt_icon(8, 32)))  # череп
        self.setWindowIcon(icon)
        self.tray = QSystemTrayIcon(icon, self)
        self.tray.setToolTip("Audarma")
        menu = QMenu()
        menu.setStyleSheet(APP_QSS + "QMenu{background:#1d1d24;}"
                           "QMenu::item:selected{background:#33333d;}")
        act_show = menu.addAction("Показать (снимает булавку)")
        act_show.triggered.connect(self._tray_show)
        self.tray_pin = menu.addAction("Булавка: прятаться с игрой")
        self.tray_pin.setCheckable(True)
        self.tray_pin.setChecked(bool(self.cfg.get("pinned")))
        self.tray_pin.triggered.connect(self.toggle_pinned)
        menu.addSeparator()

        def quit_app():
            self._quitting = True
            self.close()

        menu.addAction("Выход").triggered.connect(quit_app)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda r: r == QSystemTrayIcon.ActivationReason.Trigger
            and self._tray_show())
        self.tray.show()

    def _tray_show(self):
        if self.cfg.get("pinned"):
            self.cfg["pinned"] = False
            core.save_config(self.cfg)
            self.pin_btn.setChecked(False)
            self.tray_pin.setChecked(False)
            self.set_status("булавка снята — окно всегда видно")
        self._pin_hidden = False
        self.show()
        self.raise_()

    # ---------- иконки ----------

    def _build_icons(self):
        self.icons = {}
        for name in ("plug", "play", "pause", "search", "mountain", "drop",
                     "funnel", "scroll", "pin", "clear", "gear", "close"):
            self.icons[name] = QIcon(pil_pixmap(core.draw_ui_icon(name, 18)))

    # ---------- UI ----------

    def _btn(self, icon, tip, cb, checkable=False):
        b = QToolButton()
        b.setIcon(self.icons[icon])
        b.setIconSize(QSize(17, 17))
        b.setToolTip(tip)
        b.setCheckable(checkable)
        b.clicked.connect(cb)
        return b

    def _build_ui(self):
        self.root_box = QVBoxLayout(self)
        self.root_box.setContentsMargins(8, 18, 8, 8)
        self.root_box.setSpacing(5)

        # верхняя панель (умеет прятаться, пока мышь не на окне).
        # ВАЖНО: без setStyleSheet("background:transparent") — он каскадом
        # красил и кнопки, убивая подсветку активного состояния
        self.bar_wrap = QWidget()
        self.bar_wrap.setAttribute(Qt.WA_TranslucentBackground, True)
        sp = self.bar_wrap.sizePolicy()
        sp.setRetainSizeWhenHidden(True)  # место сохраняется — ничего не прыгает
        self.bar_wrap.setSizePolicy(sp)
        bar = QHBoxLayout(self.bar_wrap)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(4)
        self.src_btn = QPushButton(" OCR")
        self.src_btn.setIcon(self.icons["plug"])
        self.src_btn.setToolTip("Источник чата (клик — переключить)")
        self.src_btn.clicked.connect(self.toggle_source)
        bar.addWidget(self.src_btn)
        self.pause_btn = self._btn("pause", "Пауза/продолжить", self.toggle_pause)
        bar.addWidget(self.pause_btn)
        self.search_btn = self._btn("search", "Поиск-фильтр", self.toggle_search, True)
        bar.addWidget(self.search_btn)
        self.dungeon_btn = self._btn("mountain", "Фильтр данжей/рейдов", self.open_dungeons, True)
        bar.addWidget(self.dungeon_btn)
        self.ghost_btn = self._btn("drop", "Фон: полный / полупрозрачный / прозрачный", self.toggle_ghost)
        bar.addWidget(self.ghost_btn)
        self.mute_btn = self._btn("funnel", "Фильтр сообщений вкл/выкл",
                                  self.toggle_mutes, True)
        self.mute_btn.setChecked(bool(self.cfg.get("mutes_enabled", True)))
        bar.addWidget(self.mute_btn)
        self.scroll_btn = self._btn(
            "scroll", "Автопрокрутка к новым сообщениям",
            self.toggle_autoscroll, True)
        self.scroll_btn.setChecked(True)
        bar.addWidget(self.scroll_btn)
        self.pin_btn = self._btn("pin", "Прятаться вместе с игрой", self.toggle_pinned, True)
        self.pin_btn.setChecked(bool(self.cfg.get("pinned")))
        bar.addWidget(self.pin_btn)
        bar.addWidget(self._btn("clear", "Очистить", self.clear_log))
        bar.addStretch(1)
        self.limit_lbl = QLabel("")
        self.limit_lbl.setStyleSheet(
            "color:#888; background:transparent; padding-right:2px;")
        self.limit_lbl.setToolTip(
            "Лимиты Gemini: за минуту (из 15) · за день (из 1500)")
        bar.addWidget(self.limit_lbl)
        self.status_dot = QLabel("●")
        self.status_dot.setStyleSheet("color:#e0b23f; font-size:12pt; background:transparent;")
        bar.addWidget(self.status_dot)
        bar.addWidget(self._btn("gear", "Настройки", self.open_settings))
        bar.addWidget(self._btn("close", "Закрыть", self.close))
        self.root_box.addWidget(self.bar_wrap)

        # вкладки (прячутся вместе с панелью — без наведения только чат)
        self.tabbar_wrap = QWidget()
        self.tabbar_wrap.setAttribute(Qt.WA_TranslucentBackground, True)
        tsp = self.tabbar_wrap.sizePolicy()
        tsp.setRetainSizeWhenHidden(True)  # место сохраняется — лента не прыгает
        self.tabbar_wrap.setSizePolicy(tsp)
        self.tabbar = QHBoxLayout(self.tabbar_wrap)
        self.tabbar.setContentsMargins(0, 0, 0, 0)
        self.tabbar.setSpacing(4)
        self.tabbar.addStretch(1)
        self.root_box.addWidget(self.tabbar_wrap)

        self.stack = QStackedWidget()
        self.stack.setStyleSheet("background:transparent;")
        self.views = []
        for _ in self.cfg["tabs"]:
            self._make_view()
        self.active_tab = 0
        self._rebuild_tabbar()
        self.root_box.addWidget(self.stack, 1)

        # плавающая кнопка «к последнему» — видна, когда автопрокрутка на паузе
        self.jump_btn = QToolButton(self)
        self.jump_btn.setIcon(self.icons["scroll"])
        self.jump_btn.setIconSize(QSize(18, 18))
        self.jump_btn.setToolTip("К последнему сообщению")
        self.jump_btn.setFixedSize(34, 34)
        self.jump_btn.setStyleSheet(
            f"QToolButton{{background:{ACCENT};border-radius:17px;}}"
            "QToolButton:hover{background:#5a6dc0;}")
        self.jump_btn.clicked.connect(lambda: self._set_autoscroll(True))
        self.jump_btn.hide()

        # поиск (скрыт)
        self.search_row = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("поиск: показываются только совпадения")
        self.search_edit.textChanged.connect(self._search_changed)
        self.search_count = QLabel("")
        self.search_count.setStyleSheet("color:#888; background:transparent;")
        self.search_row.addWidget(self.search_edit, 1)
        self.search_row.addWidget(self.search_count)
        self.search_wrap = QWidget()
        self.search_wrap.setLayout(self.search_row)
        self.search_wrap.hide()
        self.root_box.addWidget(self.search_wrap)

        # ответ (прячется вместе с панелью)
        self.reply_wrap = QWidget()
        self.reply_wrap.setAttribute(Qt.WA_TranslucentBackground, True)
        rsp = self.reply_wrap.sizePolicy()
        rsp.setRetainSizeWhenHidden(True)
        self.reply_wrap.setSizePolicy(rsp)
        reply = QHBoxLayout(self.reply_wrap)
        reply.setContentsMargins(0, 0, 0, 0)
        self.reply_target = None
        self.target_chip = QPushButton()
        self.target_chip.setStyleSheet(
            "background:#3a2440; color:#ff80ff; border-radius:10px;"
            "padding:3px 10px;")
        self.target_chip.setToolTip("Адресат шёпота (клик — убрать)")
        self.target_chip.clicked.connect(self.clear_reply_target)
        self.target_chip.hide()
        reply.addWidget(self.target_chip)
        self.reply_edit = QLineEdit()
        self.reply_edit.setPlaceholderText("ответ по-русски → EN в буфер (или /cbpos ...)")
        self.reply_edit.returnPressed.connect(self.translate_outgoing)
        from PySide6.QtGui import QShortcut, QKeySequence
        sc = QShortcut(QKeySequence("Escape"), self.reply_edit)
        sc.setContext(Qt.WidgetShortcut)
        sc.activated.connect(self.clear_reply_target)
        self.en_btn = QPushButton(
            self.cfg.get("outgoing_target", "en").upper())
        self.en_btn.setStyleSheet(f"background:{ACCENT};")
        self.en_btn.setToolTip("Перевести и скопировать в буфер")
        self.en_btn.clicked.connect(self.translate_outgoing)
        grip = QSizeGrip(self)
        reply.addWidget(self.reply_edit, 1)
        reply.addWidget(self.en_btn)
        reply.addWidget(grip, 0, Qt.AlignBottom)
        self.root_box.addWidget(self.reply_wrap)

        self.setStyleSheet(APP_QSS)
        self._apply_dungeon_btn()

    def _make_view(self):
        view = MessageView(self)
        self.views.append(view)
        self.stack.addWidget(view)
        return view

    def _rebuild_tabbar(self):
        while self.tabbar.count():
            item = self.tabbar.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for i, tcfg in enumerate(self.cfg["tabs"]):
            b = QPushButton(tcfg["name"])
            active = i == getattr(self, "active_tab", 0)
            b.setStyleSheet(
                f"background:{ACCENT if active else '#22222b'};"
                f"color:{'#fff' if active else '#9a9aa8'};"
                "border-radius: 11px; padding: 3px 14px;"
                f"border: 1px solid {'#5d70c4' if active else '#2e2e3a'};")
            b.clicked.connect(lambda _, i=i: self.select_tab(i))
            b.setContextMenuPolicy(Qt.CustomContextMenu)
            b.customContextMenuRequested.connect(
                lambda _, i=i: self.edit_tab(i))
            self.tabbar.addWidget(b)
        plus = QPushButton("+")
        plus.setStyleSheet(
            "background:#22222b; color:#9a9aa8; border-radius: 11px;"
            "padding: 3px 10px; border: 1px solid #2e2e3a;")
        plus.clicked.connect(self.add_tab)
        self.tabbar.addWidget(plus)
        self.tabbar.addStretch(1)

    def _scroll_changed(self, view):
        # реагируем только на активную вкладку и не на собственный автоскролл
        if self._scroll_guard or view is not self.stack.currentWidget():
            return
        sb = view.verticalScrollBar()
        at_bottom = sb.value() >= sb.maximum() - 4
        if at_bottom != self.autoscroll:
            self.autoscroll = at_bottom
            self.scroll_btn.setChecked(at_bottom)
            self._update_jump_btn()

    def _set_autoscroll(self, on):
        self.autoscroll = on
        self.scroll_btn.setChecked(on)
        if on:
            self._scroll_guard = True
            for v in self.views:
                sb = v.verticalScrollBar()
                sb.setValue(sb.maximum())
            self._scroll_guard = False
        self._update_jump_btn()

    def _update_jump_btn(self):
        if not hasattr(self, "jump_btn"):
            return
        show = not self.autoscroll
        self.jump_btn.setVisible(show)
        if show:
            self._place_jump()
            self.jump_btn.raise_()

    def _place_jump(self):
        g = self.stack.geometry()
        self.jump_btn.move(
            g.right() - self.jump_btn.width() - 10,
            g.bottom() - self.jump_btn.height() - 6)

    def toggle_autoscroll(self):
        self._set_autoscroll(not self.autoscroll)
        self.set_status("автопрокрутка включена" if self.autoscroll
                        else "автопрокрутка на паузе — долистай вниз, чтобы вернуть")

    def select_tab(self, i):
        self.active_tab = max(0, min(i, len(self.views) - 1))
        self.stack.setCurrentIndex(self.active_tab)
        self._rebuild_tabbar()

    # ---------- статус ----------

    def set_status(self, text):
        self.status_text = text or ""
        low = self.status_text.lower()
        if any(k in low for k in ("не найден", "ошибка", "недоступ",
                                  "не удалось", "вышла", "не принят")):
            color = "#e05555"
        elif any(k in low for k in ("жду", "свёрнут", "паузе", "выбери", "ищу")):
            color = "#e0b23f"
        else:
            color = "#58c470"
        self.status_dot.setStyleSheet(
            f"color:{color}; font-size:12pt; background:transparent;")
        self.status_dot.setToolTip(self.status_text)

    # ---------- рендер сообщений ----------

    def _font_pts(self):
        return int(self.cfg.get("font_size", 11))

    def _hl_regex(self):
        """Скомпилированные правила подсветки: (regex, [цвета по группам])."""
        rules = tuple(
            (tuple(h["words"]), h["color"]) for h in self.cfg.get("highlights", [])
            if h.get("words"))
        if getattr(self, "_hl_key", None) != rules:
            pats, colors = [], []
            for i, (words, color) in enumerate(rules):
                ws = [re.escape(w.lower()) for w in words if w]
                if not ws:
                    continue
                pats.append(
                    f"(?P<g{len(colors)}>(?<![a-zа-яё0-9])(?:{'|'.join(ws)})"
                    r"(?![a-zа-яё0-9]))")
                colors.append(color)
            self._hl_key = rules
            self._hl_re = re.compile("|".join(pats), re.IGNORECASE) if pats else None
            self._hl_colors = colors
        return self._hl_re, getattr(self, "_hl_colors", [])

    def _hl(self, text):
        """Экранирует текст и оборачивает ключевые слова бейджем."""
        rx, colors = self._hl_regex()
        if rx is None:
            return esc(text)
        out, pos = [], 0
        for m in rx.finditer(text):
            gi = next(i for i in range(len(colors))
                      if m.group(f"g{i}") is not None)
            c = colors[gi]
            out.append(esc(text[pos:m.start()]))
            out.append(
                f'<span style="background-color:{blend(c)};color:{c};'
                f'font-weight:600">&nbsp;{esc(m.group(0))}&nbsp;</span>')
            pos = m.end()
        out.append(esc(text[pos:]))
        return "".join(out)

    def fmt(self, text):
        """Метки цели картинками + подсветка ключевых слов."""
        out, pos = [], 0
        for m in core.RT_RE.finditer(text):
            n = core.RT_ALIASES.get(m.group(1).lower())
            if n is None:
                continue
            out.append(self._hl(text[pos:m.start()]))
            out.append(f'<img src="rt:{n}">')
            pos = m.end()
        out.append(self._hl(text[pos:]))
        return "".join(out)

    CH_CMDS = {"say": "/s", "yell": "/y", "guild": "/g", "officer": "/o",
               "party": "/p", "raid": "/raid", "raid_warning": "/rw"}
    CH_LABELS = {"say": "Сказать", "yell": "Крик", "guild": "Гильдия",
                 "officer": "Офицерский", "party": "Группа", "raid": "Рейд",
                 "raid_warning": "Рейд-объявление"}

    def _chan_cmd(self, meta):
        """(команда, подпись) для быстрого ответа в канал сообщения."""
        mtype = meta.get("mtype")
        if mtype == "channel":
            idx = meta.get("chan_idx")
            if idx:
                return f"/{idx}", meta.get("chan") or f"Канал {idx}"
            return None, None
        cmd = self.CH_CMDS.get(mtype)
        return (cmd, self.CH_LABELS.get(mtype, mtype)) if cmd else (None, None)

    def _type_style(self, mtype):
        st = self.cfg.get("chat_styles", {}).get(mtype) or {}
        css = ""
        if st.get("bold"):
            css += "font-weight:600;"
        if st.get("italic"):
            css += "font-style:italic;"
        return css

    def entry_html(self, entry, tcfg):
        base = self._font_pts()
        small = max(7, base - 2)
        if entry["kind"] == "out":
            target = entry.get("target")
            who = (f'Ты → <span style="color:#ff80ff">{esc(target)}</span>: '
                   if target else "Ты: ")
            return (f'<div style="font-size:{small}pt;color:#7a7a88">{who}'
                    f'{esc(entry["orig"])}</div>'
                    f'<div style="font-size:{base}pt;color:#7dd87d">'
                    f'{esc(entry["trans"])}</div><div>&nbsp;</div>')
        if entry["kind"] == "err":
            return (f'<div style="font-size:{base}pt;color:#e07a7a">'
                    f'{esc(entry["text"])}</div>')

        meta = entry.get("meta") or {}
        mtype = meta.get("mtype", "say")
        color = self.cfg["chat_colors"].get(mtype, FG)
        uid = entry.get("uid", 0)
        body = meta.get("body", "")
        prov = core.effective_provider(self.cfg, (tcfg or {}).get("translator"))
        shown = (meta.get("translations") or {}).get(prov) or body
        if entry.get("show_source"):
            shown = body

        family = self.cfg.get("font_family", "Segoe UI")
        tstyle = self._type_style(mtype)
        # подсветка выбранного рисуется в MessageView.paintEvent (скруглённая
        # с отступами) — тут только небольшой отступ между сообщениями
        parts = [f'<div style="font-size:{base}pt;line-height:125%;'
                 f"font-family:'{family}';margin-bottom:5px;"
                 f"margin-left:3px;margin-right:12px;{tstyle}\">"]
        parts.append(
            f'<a href="m:{uid}" style="color:{color};text-decoration:none">▌ </a>')
        if (entry["orig"] and shown != body
                and self.cfg.get("show_original", True)):
            parts.append(
                f'<a href="m:{uid}" style="color:#7a7a88;text-decoration:none;'
                f'font-size:{small}pt">{self.fmt(entry["orig"])}</a><br>')
        chan_cmd, chan_label = self._chan_cmd(meta)
        first_chunk = True
        for chunk in entry["segments"]:
            text, tag = chunk[0], chunk[1]
            nick = chunk[2] if len(chunk) > 2 else None
            ccolor = tag.split(":", 1)[1] if tag.startswith("color:") else \
                self.cfg["chat_colors"].get(tag.split(":", 1)[-1], FG)
            if nick:
                parts.append(
                    f'<a href="nk:{esc(nick)}" style="color:{ccolor};'
                    f'text-decoration:none">{esc(text)}</a>')
            elif first_chunk and chan_cmd:
                # клик по метке канала -> ответ в этот канал
                parts.append(
                    f'<a href="c:{uid}"'
                    f' style="color:{ccolor};text-decoration:none">'
                    f'{self.fmt(text)}</a>')
            else:
                parts.append(
                    f'<a href="m:{uid}" style="color:{ccolor};'
                    f'text-decoration:none">{self.fmt(text)}</a>')
            first_chunk = False
        parts.append(
            f'<a href="m:{uid}" style="color:{color};text-decoration:none">'
            f'{self.fmt(shown)}</a>')
        # маркер фактического переводчика: ✦ gemini, G google, D deepl;
        # при фолбэке видно подмену: ✦→G
        if shown != body and "translations" in meta:
            marks = {"google": "G", "deepl": "D", "gemini": "✦"}
            actual = (meta.get("translated_by") or {}).get(prov, prov)
            mark = marks.get(actual, "?") if actual == prov else \
                f"{marks.get(prov, '?')}→{marks.get(actual, '?')}"
            parts.append(
                f' <span style="color:#555;font-size:{max(6, small - 1)}pt">'
                f'{mark}</span>')
        parts.append("</div>")
        return "".join(parts)

    def set_reply_target(self, cmd, label, color="#ff80ff"):
        self.reply_target = {"cmd": cmd, "label": label}
        self.target_chip.setText(f"→ {label}  ✕")
        self.target_chip.setStyleSheet(
            f"background:{blend(color, k=0.25)}; color:{color};"
            "border-radius:10px; padding:3px 10px;")
        self.target_chip.show()
        self.reply_edit.setPlaceholderText(
            f"сообщение в «{label}» по-русски → EN даст «{cmd} …»")
        self.reply_edit.setFocus()

    def clear_reply_target(self):
        self.reply_target = None
        self.target_chip.hide()
        self.reply_edit.setPlaceholderText(
            "ответ по-русски → EN в буфер (или /cbpos ...)")

    def on_anchor(self, url):
        s = url.toString()
        if s.startswith("nk:"):
            nick = s[3:]
            self.set_reply_target(f"/w {nick}", nick)
            QGuiApplication.clipboard().setText(f"/w {nick} ")
            self.set_status(
                f"ответ для {nick}: пиши по-русски и жми EN "
                f"(или сразу Ctrl+V — «/w {nick}» уже в буфере)")
        elif s.startswith("c:"):
            try:
                uid = int(s[2:])
            except ValueError:
                return
            entry = next((e for e in self.history
                          if e.get("uid") == uid), None)
            if not entry:
                return
            meta = entry.get("meta") or {}
            cmd, label = self._chan_cmd(meta)
            if not cmd:
                return
            color = self.cfg["chat_colors"].get(meta.get("mtype"), "#7dd8d8")
            self.set_reply_target(cmd, label, color)
            QGuiApplication.clipboard().setText(cmd + " ")
            self.set_status(
                f"ответ в «{label}»: пиши по-русски и жми EN — "
                f"в буфере будет «{cmd} …»")
        elif s.startswith("m:"):
            try:
                uid = int(s[2:])
            except ValueError:
                return
            entry = next((e for e in self.history
                          if e.get("uid") == uid), None)
            if not entry:
                return
            # СРАЗУ на клике (до перевода): стоп прокрутки, подсветка, фокус
            if self.autoscroll:
                self._set_autoscroll(False)
            self._focus_uid = uid
            self._scroll_uid = uid
            meta = entry.get("meta") or {}
            body = meta.get("body")
            trans = meta.setdefault("translations", {})
            tcfg = self.cfg["tabs"][self.active_tab] \
                if self.active_tab < len(self.cfg["tabs"]) else {}
            prov = core.effective_provider(self.cfg, tcfg.get("translator"))
            need = (body and prov not in trans
                    and not entry.get("show_source")
                    and not core.mostly_cyrillic(body))
            if not need:
                if body:
                    entry["show_source"] = not entry.get("show_source")
            self.rerender(keep_scroll=True)  # мгновенно: подсветка + фиксация
            if need:
                self.set_status("перевожу…")

                def work():
                    try:
                        res = core.safe_translate(
                            core.translator_for(
                                self.cfg, prov, self.cfg["incoming_target"]),
                            body)
                        if res:
                            trans[prov] = res
                            meta.setdefault("translated_by", {})[prov] = prov
                            entry["plain"] = (entry.get("plain", "")
                                              + " " + res.lower())
                            self._scroll_uid = uid
                            self.q.put(("rerender", "переведено"))
                    except Exception as e:
                        self.q.put(("status", f"перевод недоступен: {e}"))

                threading.Thread(target=work, daemon=True).start()

    def _entry_visible(self, entry):
        if entry["kind"] != "pair":
            return True
        # мут-фильтр по оригиналу (скрывает и уже показанные сообщения)
        meta = entry.get("meta") or {}
        if core.mute_match(self.cfg,
                           entry.get("orig", "") + " " + meta.get("body", "")):
            return False
        text = entry["plain"]
        if self.search_visible:
            term = self.search_edit.text().strip().lower()
            if term and term not in text:
                return False
        if self.cfg.get("dungeon_filter"):
            if not any(p.search(text) for p in self._dungeon_patterns()):
                return False
        return True

    def _dungeon_patterns(self):
        sel = tuple(self.cfg.get("dungeon_filter") or [])
        if self._dg_key != sel:
            pats = []
            for name in sel:
                for a in self.cfg["dungeons"].get(name, []):
                    pats.append(re.compile(
                        r"(?<![a-zа-яё0-9])" + re.escape(a.lower())
                        + r"(?![a-zа-яё0-9])"))
            self._dg_key, self._dg_pats = sel, pats
        return self._dg_pats

    def rerender(self, keep_scroll=False):
        visible = 0
        for entry in self.history:
            if entry["kind"] == "pair" and self._entry_visible(entry):
                visible += 1
        for tcfg, view in zip(self.cfg["tabs"], self.views):
            parts = []
            for entry in self.history:
                if entry["kind"] == "pair" and not core.tab_matches(
                        tcfg, entry["meta"]):
                    continue
                if not self._entry_visible(entry):
                    continue
                parts.append(self.entry_html(entry, tcfg))
            view.set_all("".join(parts), keep_scroll=keep_scroll)
        if self.search_visible:
            term = self.search_edit.text().strip()
            self.search_count.setText(str(visible) if term else "")
        # держим кликнутое сообщение на виду (после перевода высота изменилась)
        if getattr(self, "_scroll_uid", None) is not None:
            uid, self._scroll_uid = self._scroll_uid, None
            self._scroll_to_uid(uid)

    def _scroll_to_uid(self, uid):
        view = self.stack.currentWidget()
        if not view:
            return
        doc = view.document()
        block = doc.firstBlock()
        target = f"m:{uid}"
        while block.isValid():
            if MessageView._block_uid(block) == target:
                rect = doc.documentLayout().blockBoundingRect(block)
                sb = view.verticalScrollBar()
                sb.setValue(max(0, int(rect.top()) - 8))
                return
            block = block.next()

    # ---------- очередь ----------

    def _drain(self):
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
                    self._uid_seq += 1
                    entry = {"kind": "pair", "orig": orig,
                             "segments": segments, "meta": meta,
                             "plain": " ".join(parts).lower(),
                             "uid": self._uid_seq}
                    self.history.append(entry)
                    del self.history[:-400]
                    if self._entry_visible(entry):
                        for tcfg, view in zip(self.cfg["tabs"], self.views):
                            if core.tab_matches(tcfg, meta):
                                view.append_html(self.entry_html(entry, tcfg))
                        # активной вкладке пришло новое — оживляем чат
                        active = self.cfg["tabs"][self.active_tab] \
                            if self.active_tab < len(self.cfg["tabs"]) else None
                        if active and core.tab_matches(active, meta):
                            self._note_activity()
                elif kind == "outgoing":
                    orig, trans = item[1], item[2]
                    target = item[3] if len(item) > 3 else None
                    clip = f"{target['cmd']} {trans}" if target else trans
                    QGuiApplication.clipboard().setText(clip)
                    entry = {"kind": "out", "orig": orig, "trans": clip,
                             "target": (target or {}).get("label"),
                             "plain": ""}
                    self.history.append(entry)
                    for tcfg, view in zip(self.cfg["tabs"], self.views):
                        view.append_html(self.entry_html(entry, tcfg))
                    self.set_status(
                        f"в буфере: {target['cmd']} … — в игре хоткей "
                        "Audarma и Ctrl+V" if target else
                        "скопировано — в игре хоткей Audarma и Ctrl+V")
                elif kind == "hotkey":
                    self._translate_clipboard()
                elif kind == "update":
                    self._show_update(item[1])
                elif kind == "clip_done":
                    res, target = item[1], item[2]
                    QGuiApplication.clipboard().setText(res)
                    self.set_status(
                        f"переведено в буфер ({target.upper()}) — "
                        "Ctrl+A, Ctrl+V в игре")
                elif kind == "rerender":
                    self.rerender(keep_scroll=True)
                    if len(item) > 1:
                        self.set_status(item[1])
                elif kind == "status":
                    self.set_status(item[1])
                elif kind == "error":
                    entry = {"kind": "err", "text": item[1], "plain": ""}
                    self.history.append(entry)
                    for tcfg, view in zip(self.cfg["tabs"], self.views):
                        view.append_html(self.entry_html(entry, tcfg))
        except queue.Empty:
            pass

    # ---------- источник/пауза ----------

    def _apply_source(self):
        source = self.cfg.get("source", "ocr")
        workers = {"ocr": self.worker, "log": self.log_worker,
                   "addon": self.bridge_worker}
        for name, w in workers.items():
            if name == source and not self.user_paused:
                w._last_status = None
                w.pause_event.clear()
            else:
                w.pause_event.set()
        self.src_btn.setText(" " + self.SOURCE_NAMES.get(source, source))
        self.pause_btn.setIcon(
            self.icons["play" if self.user_paused else "pause"])
        if self.user_paused:
            self.set_status("на паузе")
        else:
            self.set_status({"ocr": "слежу за областью чата",
                             "log": "читаю лог чата",
                             "addon": "ищу пиксельный мост аддона"}[source])

    def set_source(self, source):
        if source == "log":
            from pathlib import Path
            lp = self.cfg.get("chat_log")
            if not lp or not Path(lp).exists():
                self.choose_log()
            if not self.cfg.get("chat_log"):
                return False
            self.log_worker.reset()
        self.cfg["source"] = source
        core.save_config(self.cfg)
        self._apply_source()
        return True

    def toggle_source(self):
        order = ["addon", "ocr", "log"]
        src = self.cfg.get("source", "ocr")
        nxt = order[(order.index(src) + 1) % 3] if src in order else "addon"
        if not self.set_source(nxt) and nxt == "log":
            self.set_source(order[(order.index(nxt) + 1) % 3])

    def toggle_pause(self):
        self.user_paused = not self.user_paused
        self._apply_source()

    def choose_log(self):
        from PySide6.QtWidgets import QFileDialog
        path, _ = QFileDialog.getOpenFileName(
            self, "Выбери WoWChatLog.txt (в игре включи /chatlog)", "",
            "Логи чата (*.txt);;Все файлы (*.*)")
        if path:
            self.cfg["chat_log"] = path
            core.save_config(self.cfg)
            if self.cfg.get("source") == "log":
                self.log_worker.reset()

    def pick_region(self):
        self._selector_active = True
        self.hide()

        def done(region):
            self._selector_active = False
            self.show()
            if region:
                l, t, r, b = region
                hwnd = title = None
                if core.IS_WIN:
                    hwnd, title = core.top_window_at((l + r) // 2, (t + b) // 2)
                    if hwnd:
                        import ctypes
                        pid = ctypes.c_ulong()
                        core.user32.GetWindowThreadProcessId(
                            hwnd, ctypes.byref(pid))
                        if pid.value == os.getpid():
                            hwnd, title = None, ""  # не привязываемся к себе
                else:
                    # на Mac привязываем область к окну игры (если оно есть)
                    g = core.game_window(self.cfg.get("window_title"))
                    if g:
                        hwnd, title = g, "World of Warcraft"
                if hwnd and title:
                    ox, oy = core.window_origin(hwnd)
                    self.cfg["window_title"] = title
                    self.cfg["region"] = [l - ox, t - oy, r - ox, b - oy]
                    self.set_status(f"окно: «{title}», область {r - l}×{b - t}")
                else:
                    self.cfg["window_title"] = None
                    self.cfg["region"] = region
                    self.set_status(f"область экрана: {r - l}×{b - t}")
                core.save_config(self.cfg)
                self.worker._hwnd = None
                self.worker._last_status = None
                self.worker.seen.clear()
                self.worker.recent.clear()

        self._selector = RegionSelector(done)
        QTimer.singleShot(150, self._selector.showFullScreen)

    # ---------- фильтры ----------

    def toggle_search(self):
        self.search_visible = not self.search_visible
        self.search_btn.setChecked(self.search_visible)
        self.search_wrap.setVisible(self.search_visible)
        if self.search_visible:
            self.search_edit.setFocus()
        else:
            self.search_edit.clear()
            self.rerender()

    def _search_changed(self):
        if getattr(self, "_search_job", None):
            self._search_job.stop()
        self._search_job = QTimer(self, singleShot=True, interval=250,
                                  timeout=self.rerender)
        self._search_job.start()

    def _apply_dungeon_btn(self):
        self.dungeon_btn.setChecked(bool(self.cfg.get("dungeon_filter")))

    # ---------- капля / булавка ----------

    def toggle_ghost(self):
        self.cfg["ghost"] = (int(self.cfg.get("ghost") or 0) + 1) % 3
        core.save_config(self.cfg)
        self._apply_ghost()
        self.set_status({0: "фон: полный", 1: "фон: полупрозрачный",
                         2: "фон: прозрачный"}[self.cfg["ghost"]])

    def _apply_ghost(self):
        mode = int(self.cfg.get("ghost") or 0)
        # alpha=2 (не 0!) в прозрачном режиме: визуально невидимо, но пиксели
        # непрозрачны, иначе Windows пропускает клики сквозь окно в игру
        alpha = {0: 245, 1: 150, 2: 2}[mode]
        self._bg_alpha = alpha
        self._base_opacity = self.cfg.get("opacity", 1.0) if mode == 0 else 1.0
        if not getattr(self, "_chat_hidden", False):
            self.setWindowOpacity(self._base_opacity)
        # индикация режима на самой кнопке-капле
        self.ghost_btn.setProperty("ghostmode", str(mode))
        self.ghost_btn.style().unpolish(self.ghost_btn)
        self.ghost_btn.style().polish(self.ghost_btn)
        self.update()

    def paintEvent(self, e):
        from PySide6.QtGui import QPainter, QBrush
        alpha = getattr(self, "_bg_alpha", 245)
        mode = int(self.cfg.get("ghost") or 0)
        rect = self.rect()
        # полный фон — плашка на всё окно; полу/прозрачный — от вкладок вниз,
        # кнопки «парят». В прозрачном alpha=2: невидимо, но зона ленты
        # ловит клики (иначе Windows пропускает их сквозь окно в игру).
        if mode > 0 and hasattr(self, "bar_wrap"):
            rect = rect.adjusted(0, self.bar_wrap.geometry().bottom() + 4, 0, 0)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setBrush(QBrush(QColor(20, 20, 25, alpha)))
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(rect, 8, 8)

    def toggle_mutes(self):
        self.cfg["mutes_enabled"] = not self.cfg.get("mutes_enabled", True)
        core.save_config(self.cfg)
        self.mute_btn.setChecked(bool(self.cfg["mutes_enabled"]))
        self.rerender(keep_scroll=True)
        n = sum(1 for r in self.cfg.get("mutes", []) if r.get("on", True))
        self.set_status(
            f"фильтр включён ({n} правил)" if self.cfg["mutes_enabled"]
            else "фильтр выключен — показывается всё")

    def toggle_pinned(self):
        self.cfg["pinned"] = not self.cfg.get("pinned")
        core.save_config(self.cfg)
        self.pin_btn.setChecked(bool(self.cfg["pinned"]))
        if hasattr(self, "tray_pin"):
            self.tray_pin.setChecked(bool(self.cfg["pinned"]))
        self._pin_hwnd = None  # перепривязка к окну игры

    def _pin_tick(self):
        if not self.cfg.get("pinned") or getattr(self, "_selector_active", False):
            if self._pin_hidden:
                self._pin_hidden = False
                self.show()
            return
        hw = self._pin_hwnd
        # кэш перепроверяем: handle мог достаться чужому окну
        if not core.window_is_game(hw):
            hw = core.game_window(self.cfg.get("window_title"))
            self._pin_hwnd = hw
        show = True
        if hw:
            show = (not core.window_is_minimized(hw)
                    and core.window_is_frontmost(hw))
        if show and self._pin_hidden:
            self._pin_hidden = False
            self.show()
        elif not show and not self._pin_hidden:
            self._pin_hidden = True
            self.hide()

    # ---------- действия ----------

    def clear_log(self):
        self.history.clear()
        for view in self.views:
            view.clear()

    def translate_outgoing(self):
        message = self.reply_edit.text().strip()
        if not message:
            return
        m = re.fullmatch(
            r"/cbpos\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)", message)
        if m:
            self.reply_edit.clear()
            x, y, cell, cols, rows = map(int, m.groups())
            self.cfg["bridge_hint"] = [x, y, cell, cols, rows]
            core.save_config(self.cfg)
            self.bridge_worker._anchor = None
            self.bridge_worker.last_seq = None
            self.set_status(f"позиция моста принята: {x},{y} {cols}×{rows}")
            return
        self.reply_edit.clear()
        self.set_status("перевожу…")
        target = self.reply_target

        def work():
            try:
                result = core.safe_translate(
                    core.make_translator(self.cfg, self.cfg["outgoing_target"]),
                    message)
            except Exception:
                try:  # фолбэк исходящих на Google
                    result = core.safe_translate(
                        core.translator_for(
                            self.cfg, "google", self.cfg["outgoing_target"]),
                        message)
                except Exception as e:
                    self.q.put(("status", f"перевод недоступен: {e}"))
                    return
            self.q.put(("outgoing", message, result, target))

        threading.Thread(target=work, daemon=True).start()

    # ---------- геометрия окна ----------

    def _restore_geometry(self):
        geo = self.cfg.get("window_geometry")
        if isinstance(geo, list) and len(geo) == 4:
            x, y, w, h = geo
            # не даём окну «уехать» за пределы экранов (сменился монитор)
            screens = QRect()
            for s in QGuiApplication.screens():
                screens = screens.united(s.availableGeometry())
            w = max(300, min(int(w), screens.width()))
            h = max(240, min(int(h), screens.height()))
            x = max(screens.left(), min(int(x), screens.right() - 120))
            y = max(screens.top(), min(int(y), screens.bottom() - 120))
            self.setGeometry(x, y, w, h)
        else:
            self.resize(430, 560)

    def _save_geometry(self):
        g = self.geometry()
        self.cfg["window_geometry"] = [g.x(), g.y(), g.width(), g.height()]
        core.save_config(self.cfg)

    def moveEvent(self, e):
        if hasattr(self, "_geo_timer") and not self._pin_hidden:
            self._geo_timer.start()
        super().moveEvent(e)

    def resizeEvent(self, e):
        if hasattr(self, "_geo_timer") and not self._pin_hidden:
            self._geo_timer.start()
        if getattr(self, "jump_btn", None) and self.jump_btn.isVisible():
            QTimer.singleShot(0, self._place_jump)
        super().resizeEvent(e)

    # ---------- перетаскивание ----------

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and e.position().y() < 40:
            self._drag_pos = e.globalPosition().toPoint() - self.pos()

    def mouseMoveEvent(self, e):
        if self._drag_pos and e.buttons() & Qt.LeftButton:
            self.move(e.globalPosition().toPoint() - self._drag_pos)

    def mouseReleaseEvent(self, e):
        self._drag_pos = None

    def _unregister_hotkey(self):
        try:
            if core.IS_MAC:
                hk = getattr(self, "_mac_hotkey", None)
                if hk:
                    hk.unregister()
            else:
                core.user32.UnregisterHotKey(int(self.winId()), self._hotkey_id)
        except Exception:
            pass

    def closeEvent(self, e):
        # крестик сворачивает в трей; настоящий выход — из меню трея
        if not getattr(self, "_quitting", False) and self.tray.isVisible():
            e.ignore()
            self.hide()
            if not getattr(self, "_tray_hint_shown", False):
                self._tray_hint_shown = True
                from PySide6.QtWidgets import QSystemTrayIcon
                self.tray.showMessage(
                    "Audarma",
                    "Свернулся в трей: клик по иконке — открыть, "
                    "правый клик — меню и выход",
                    QSystemTrayIcon.MessageIcon.Information, 3500)
            return
        for w in (self.worker, self.log_worker, self.bridge_worker):
            w.stop_event.set()
        core.gemini_store_usage(self.cfg)
        self._unregister_hotkey()
        self._save_geometry()
        self.tray.hide()
        e.accept()

    # ---------- диалоги (заглушки до следующего шага) ----------

    def open_settings(self):
        from wow_translator_qt_dialogs import SettingsDialog
        SettingsDialog(self).exec()

    def open_dungeons(self):
        from wow_translator_qt_dialogs import DungeonsDialog
        DungeonsDialog(self).exec()
        self._apply_dungeon_btn()

    def open_channels(self):
        from wow_translator_qt_dialogs import ChannelsDialog
        ChannelsDialog(self).exec()

    def edit_tab(self, i):
        from wow_translator_qt_dialogs import TabDialog
        TabDialog(self, i).exec()
        self._rebuild_tabbar()
        self.rerender()

    def add_tab(self):
        self.cfg["tabs"].append({
            "name": f"Вкладка {len(self.cfg['tabs']) + 1}",
            "types": [k for k, _ in core.CHANNEL_TYPES],
            "channels": [], "translator": "google",  # по умолчанию Google
        })
        core.save_config(self.cfg)
        self._make_view()
        self.select_tab(len(self.views) - 1)
        self.rerender()
        self.edit_tab(self.active_tab)


def main():
    # на macOS Qt по умолчанию меняет местами Ctrl и Cmd — отключаем, чтобы
    # модификаторы в настройках хоткея были физическими
    from PySide6.QtCore import QCoreApplication
    QCoreApplication.setAttribute(Qt.AA_MacDontSwapCtrlAndMeta, True)
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)  # живём в трее, пока не «Выход»
    win = Overlay()
    win.show()
    app.exec()


if __name__ == "__main__":
    main()
