# -*- coding: utf-8 -*-
"""Диалоги Qt-версии: настройки, каналы, данжи, вкладка."""

import threading

import wow_translator as core

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QRadioButton, QScrollArea, QSlider, QSpinBox, QVBoxLayout,
    QWidget, QButtonGroup,
)

ACCENT = "#4a5db0"


def header(layout, text):
    lbl = QLabel(text)
    lbl.setStyleSheet("color:#7f7f8c; margin-top:6px;")
    layout.addWidget(lbl)
    line = QFrame()
    line.setFrameShape(QFrame.HLine)
    line.setStyleSheet("color:#26262e; background:#26262e; max-height:1px;")
    layout.addWidget(line)


class Dark(QDialog):
    def __init__(self, owner, title):
        super().__init__(owner, Qt.WindowStaysOnTopHint | Qt.Dialog)
        self.owner = owner
        self.cfg = owner.cfg
        self.setWindowTitle(title)
        self.setStyleSheet(owner.styleSheet() + "QDialog{background:#141419;}")


class SettingsDialog(Dark):
    def __init__(self, owner):
        super().__init__(owner, "Настройки")
        box = QVBoxLayout(self)
        box.setSpacing(4)

        # --- источник ---
        header(box, "ИСТОЧНИК ЧАТА")
        self.src_group = QButtonGroup(self)
        for val, label in (
            ("addon", "ADDON — аддон ChatBridge (точно и мгновенно)"),
            ("ocr", "OCR — распознавание области экрана"),
            ("log", "CHAT — лог WoWChatLog.txt (может запаздывать)"),
        ):
            rb = QRadioButton(label)
            rb.setChecked(self.cfg.get("source") == val)
            rb.toggled.connect(
                lambda on, v=val: on and self._set_source(v))
            self.src_group.addButton(rb)
            box.addWidget(rb)
        row = QHBoxLayout()
        b1 = QPushButton("Область чата (для OCR)…")
        b1.clicked.connect(lambda: (self.owner.pick_region(),))
        b2 = QPushButton("Файл лога…")
        b2.clicked.connect(self.owner.choose_log)
        row.addWidget(b1)
        row.addWidget(b2)
        row.addStretch(1)
        box.addLayout(row)

        # --- переводчик ---
        header(box, "ПЕРЕВОДЧИК")
        self.tr_group = QButtonGroup(self)
        for val, label in (
            ("google", "Google Translate — без ключа"),
            ("deepl", "DeepL — точнее, нужен API-ключ"),
            ("gemini", "Gemini — нейроперевод с WoW-промптом, нужен ключ"),
        ):
            rb = QRadioButton(label)
            rb.setChecked(self.cfg.get("translator") == val)
            rb.toggled.connect(lambda on, v=val: on and self._set_tr(v))
            self.tr_group.addButton(rb)
            box.addWidget(rb)

        self._key_row(box, "DeepL ключ:", "deepl_api_key",
                      "ключ на deepl.com/pro-api; 500 тыс. знаков/мес бесплатно",
                      self._check_deepl)
        self._key_row(box, "Gemini ключ:", "gemini_api_key",
                      "ключ на aistudio.google.com/apikey; ~1500 переводов/день",
                      self._check_gemini)

        # --- вид ---
        header(box, "ВИД")
        vrow = QHBoxLayout()
        vrow.addWidget(QLabel("шрифт"))
        spin = QSpinBox()
        spin.setRange(8, 24)
        spin.setValue(int(self.cfg.get("font_size", 11)))
        spin.valueChanged.connect(self._font_changed)
        vrow.addWidget(spin)
        vrow.addWidget(QLabel("прозрачность (полный фон)"))
        sl = QSlider(Qt.Horizontal)
        sl.setRange(30, 100)
        sl.setValue(int(self.cfg.get("opacity", 1.0) * 100))
        sl.valueChanged.connect(self._opacity_changed)
        sl.setFixedWidth(110)
        vrow.addWidget(sl)
        vrow.addStretch(1)
        box.addLayout(vrow)

        cb = QCheckBox("Показывать оригинал над переводом")
        cb.setChecked(bool(self.cfg.get("show_original", True)))
        cb.toggled.connect(self._orig_changed)
        box.addWidget(cb)

        # --- каналы ---
        header(box, "КАНАЛЫ И ВКЛАДКИ")
        crow = QHBoxLayout()
        bch = QPushButton("Каналы перевода…")
        bch.clicked.connect(self.owner.open_channels)
        bdg = QPushButton("Данжи и аббревиатуры…")
        bdg.clicked.connect(lambda: DungeonsDialog(self.owner).exec())
        crow.addWidget(bch)
        crow.addWidget(bdg)
        crow.addStretch(1)
        box.addLayout(crow)
        hint = QLabel("Вкладки: «+» добавляет, правый клик по вкладке — её настройки")
        hint.setStyleSheet("color:#666;")
        box.addWidget(hint)

        done = QPushButton("Готово")
        done.clicked.connect(self.accept)
        box.addWidget(done, 0, Qt.AlignCenter)

    def _set_source(self, v):
        if not self.owner.set_source(v):
            pass

    def _set_tr(self, v):
        self.cfg["translator"] = v
        core.save_config(self.cfg)
        core.reset_translator_cache()

    def _font_changed(self, v):
        self.cfg["font_size"] = int(v)
        core.save_config(self.cfg)
        for view in self.owner.views:
            view.refresh_icons()
        self.owner.rerender(keep_scroll=True)

    def _opacity_changed(self, v):
        self.cfg["opacity"] = v / 100.0
        core.save_config(self.cfg)
        self.owner._apply_ghost()

    def _orig_changed(self, on):
        self.cfg["show_original"] = bool(on)
        core.save_config(self.cfg)
        self.owner.rerender(keep_scroll=True)

    def _key_row(self, box, label, cfg_key, hint, checker):
        row = QHBoxLayout()
        lbl = QLabel(label)
        lbl.setFixedWidth(80)
        row.addWidget(lbl)
        edit = QLineEdit(self.cfg.get(cfg_key, ""))
        edit.setEchoMode(QLineEdit.Password)
        row.addWidget(edit, 1)
        eye = QPushButton("👁")
        eye.setFixedWidth(30)

        def toggle_eye():
            hidden = edit.echoMode() == QLineEdit.Password
            edit.setEchoMode(QLineEdit.Normal if hidden else QLineEdit.Password)

        eye.clicked.connect(toggle_eye)
        row.addWidget(eye)
        check = QPushButton("Проверить")
        check.setStyleSheet(f"background:{ACCENT};")
        row.addWidget(check)
        box.addLayout(row)
        result = QLabel(hint)
        result.setStyleSheet("color:#555;")
        box.addWidget(result)

        def save():
            self.cfg[cfg_key] = edit.text().strip()
            core.save_config(self.cfg)
            core.reset_translator_cache()

        def run_check():
            key = edit.text().strip()
            if not key:
                result.setText("введи ключ")
                result.setStyleSheet("color:#e0b23f;")
                return
            result.setText("проверяю…")
            result.setStyleSheet("color:#888;")

            def work():
                ok, extra, msg = checker(key)

                def apply():
                    if ok:
                        self.cfg[cfg_key] = key
                        self.cfg.update(extra)
                        core.save_config(self.cfg)
                        core.reset_translator_cache()
                    result.setText(msg)
                    result.setStyleSheet(
                        "color:#58c470;" if ok else "color:#e05555;")

                from PySide6.QtCore import QTimer
                QTimer.singleShot(0, apply)

            threading.Thread(target=work, daemon=True).start()

        check.clicked.connect(run_check)
        edit.returnPressed.connect(run_check)
        edit.editingFinished.connect(save)

    @staticmethod
    def _check_deepl(key):
        ok, host, msg = core.deepl_check_key(key)
        return ok, {"deepl_endpoint": host} if ok else {}, msg

    @staticmethod
    def _check_gemini(key):
        ok, msg = core.gemini_check_key(key)
        return ok, {}, msg


class ChannelsDialog(Dark):
    def __init__(self, owner):
        super().__init__(owner, "Каналы")
        box = QVBoxLayout(self)
        box.addWidget(QLabel("Переводить каналы:"))

        def save():
            for key, cb in self.type_cbs.items():
                self.cfg["channels"][key] = cb.isChecked()
            for key, cb in self.chan_cbs.items():
                self.cfg["custom_channels"][key] = cb.isChecked()
            self.cfg["russian_whisper"] = self.rw.isChecked()
            core.save_config(self.cfg)

        self.type_cbs, self.chan_cbs = {}, {}
        for key, label in core.CHANNEL_TYPES:
            cb = QCheckBox(label)
            cb.setChecked(self.cfg["channels"].get(key, True))
            cb.setStyleSheet(
                f"color:{self.cfg['chat_colors'].get(key, '#ccc')};")
            cb.toggled.connect(save)
            self.type_cbs[key] = cb
            box.addWidget(cb)
            if key == "channel":
                for name in sorted(self.cfg["custom_channels"]):
                    ccb = QCheckBox("    " + name)
                    ccb.setChecked(self.cfg["custom_channels"][name])
                    ccb.setStyleSheet(
                        f"color:{self.cfg['chat_colors'].get('channel')};")
                    ccb.toggled.connect(save)
                    self.chan_cbs[name] = ccb
                    box.addWidget(ccb)

        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        line.setStyleSheet("background:#26262e; max-height:1px;")
        box.addWidget(line)
        self.rw = QCheckBox("Русский шёпот — показывать без перевода")
        self.rw.setChecked(bool(self.cfg.get("russian_whisper", True)))
        self.rw.setStyleSheet(
            f"color:{self.cfg['chat_colors'].get('whisper')};")
        self.rw.toggled.connect(save)
        box.addWidget(self.rw)

        done = QPushButton("Готово")
        done.clicked.connect(self.accept)
        box.addWidget(done, 0, Qt.AlignCenter)


class DungeonsDialog(Dark):
    def __init__(self, owner):
        super().__init__(owner, "Данжи и рейды")
        self.resize(540, 620)
        box = QVBoxLayout(self)
        box.addWidget(QLabel(
            "Галочка — показывать только про это. Справа — аббревиатуры "
            "через запятую (правятся)."))

        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.NoFrame)
        inner = QWidget()
        grid = QVBoxLayout(inner)
        grid.setSpacing(2)
        area.setWidget(inner)
        box.addWidget(area, 1)

        selected = set(self.cfg.get("dungeon_filter") or [])
        self.checks = {}

        def apply():
            self.cfg["dungeon_filter"] = [
                n for n, cb in self.checks.items() if cb.isChecked()]
            core.save_config(self.cfg)
            self.owner._dg_key = None
            self.owner._apply_dungeon_btn()
            self.owner.rerender()

        def save_abbrs(name, edit):
            self.cfg["dungeons"][name] = [
                a.strip() for a in edit.text().split(",") if a.strip()]
            core.save_config(self.cfg)
            self.owner._dg_key = None
            self.owner.rerender()

        def add_row(name):
            row = QHBoxLayout()
            cb = QCheckBox(name)
            cb.setChecked(name in selected)
            cb.setFixedWidth(190)
            cb.toggled.connect(apply)
            self.checks[name] = cb
            row.addWidget(cb)
            edit = QLineEdit(", ".join(self.cfg["dungeons"].get(name, [])))
            edit.setStyleSheet("color:#9a9aa8;")
            edit.editingFinished.connect(
                lambda n=name, w=edit: save_abbrs(n, w))
            row.addWidget(edit, 1)
            grid.addLayout(row)

        grouped = set()
        for title, names in core.DUNGEON_GROUPS:
            present = [n for n in names if n in self.cfg["dungeons"]]
            grouped.update(present)
            if not present:
                continue
            lbl = QLabel(title.upper())
            lbl.setStyleSheet("color:#e0b23f; margin-top:6px;")
            grid.addWidget(lbl)
            for name in present:
                add_row(name)
        extras = [n for n in self.cfg["dungeons"] if n not in grouped]
        if extras:
            lbl = QLabel("СВОИ")
            lbl.setStyleSheet("color:#e0b23f; margin-top:6px;")
            grid.addWidget(lbl)
            for name in sorted(extras):
                add_row(name)

        addrow = QHBoxLayout()
        self.new_name = QLineEdit()
        self.new_name.setPlaceholderText("название")
        self.new_name.setFixedWidth(170)
        self.new_abbr = QLineEdit()
        self.new_abbr.setPlaceholderText("аббревиатуры через запятую")
        badd = QPushButton("＋ Добавить")

        def add_custom():
            name = self.new_name.text().strip()
            abbrs = [a.strip() for a in self.new_abbr.text().split(",")
                     if a.strip()]
            if not name or not abbrs:
                return
            self.cfg["dungeons"][name] = abbrs
            core.save_config(self.cfg)
            self.owner._dg_key = None
            self.accept()
            DungeonsDialog(self.owner).exec()

        badd.clicked.connect(add_custom)
        addrow.addWidget(self.new_name)
        addrow.addWidget(self.new_abbr, 1)
        addrow.addWidget(badd)
        box.addLayout(addrow)

        btns = QHBoxLayout()
        reset = QPushButton("Сбросить фильтр")

        def do_reset():
            for cb in self.checks.values():
                cb.blockSignals(True)
                cb.setChecked(False)
                cb.blockSignals(False)
            apply()

        reset.clicked.connect(do_reset)
        done = QPushButton("Готово")
        done.clicked.connect(self.accept)
        btns.addWidget(reset)
        btns.addStretch(1)
        btns.addWidget(done)
        box.addLayout(btns)


class TabDialog(Dark):
    def __init__(self, owner, index):
        super().__init__(owner, "Вкладка")
        self.index = index
        tcfg = self.cfg["tabs"][index]
        box = QVBoxLayout(self)

        nrow = QHBoxLayout()
        nrow.addWidget(QLabel("Название:"))
        self.name_edit = QLineEdit(tcfg["name"])
        self.name_edit.textChanged.connect(self._save)
        nrow.addWidget(self.name_edit, 1)
        box.addLayout(nrow)

        box.addWidget(QLabel("Переводчик этой вкладки:"))
        trow = QHBoxLayout()
        self.tr_group = QButtonGroup(self)
        for val, lbl in (("default", "как в настройках"), ("google", "Google"),
                         ("deepl", "DeepL"), ("gemini", "Gemini")):
            rb = QRadioButton(lbl)
            rb.setProperty("val", val)
            rb.setChecked((tcfg.get("translator") or "default") == val)
            rb.toggled.connect(self._save)
            self.tr_group.addButton(rb)
            trow.addWidget(rb)
        trow.addStretch(1)
        box.addLayout(trow)

        box.addWidget(QLabel("В эту вкладку попадают:"))
        self.type_cbs, self.chan_cbs = {}, {}
        for key, label in core.CHANNEL_TYPES:
            cb = QCheckBox(label)
            cb.setChecked(key in tcfg["types"])
            cb.setStyleSheet(
                f"color:{self.cfg['chat_colors'].get(key, '#ccc')};")
            cb.toggled.connect(self._save)
            self.type_cbs[key] = cb
            box.addWidget(cb)
            if key == "channel":
                for name in sorted(self.cfg["custom_channels"]):
                    ccb = QCheckBox("    " + name)
                    ccb.setChecked(name in tcfg.get("channels", []))
                    ccb.setStyleSheet(
                        f"color:{self.cfg['chat_colors'].get('channel')};")
                    ccb.toggled.connect(self._save)
                    self.chan_cbs[name] = ccb
                    box.addWidget(ccb)

        btns = QHBoxLayout()
        if len(self.cfg["tabs"]) > 1:
            rm = QPushButton("Удалить вкладку")
            rm.setStyleSheet("color:#c66;")
            rm.clicked.connect(self._delete)
            btns.addWidget(rm)
        btns.addStretch(1)
        done = QPushButton("Готово")
        done.clicked.connect(self.accept)
        btns.addWidget(done)
        box.addLayout(btns)

    def _save(self, *_):
        tcfg = self.cfg["tabs"][self.index]
        name = self.name_edit.text().strip()
        if name:
            tcfg["name"] = name
        tcfg["types"] = [k for k, cb in self.type_cbs.items()
                         if cb.isChecked()]
        tcfg["channels"] = [k for k, cb in self.chan_cbs.items()
                            if cb.isChecked()]
        for rb in self.tr_group.buttons():
            if rb.isChecked():
                v = rb.property("val")
                tcfg["translator"] = None if v == "default" else v
        core.save_config(self.cfg)
        self.owner._rebuild_tabbar()
        self.owner.rerender(keep_scroll=True)

    def _delete(self):
        self.accept()
        self.cfg["tabs"].pop(self.index)
        view = self.owner.views.pop(self.index)
        self.owner.stack.removeWidget(view)
        view.deleteLater()
        core.save_config(self.cfg)
        self.owner.select_tab(0)
