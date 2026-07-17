# -*- coding: utf-8 -*-
"""Диалоги Qt-версии: настройки, каналы, данжи, вкладка."""

import threading

import wow_translator as core

from PySide6.QtCore import Qt, Signal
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


def seq_to_hotkey(seq):
    """QKeySequence -> {ctrl,alt,shift,meta,key} или None."""
    from PySide6.QtGui import QKeySequence
    if seq.isEmpty():
        return None
    kc = seq[0]
    mods = kc.keyboardModifiers() if hasattr(kc, "keyboardModifiers") else \
        Qt.KeyboardModifiers(int(kc) & int(Qt.KeyboardModifierMask))
    key = kc.key() if hasattr(kc, "key") else (int(kc) & ~int(
        Qt.KeyboardModifierMask))
    keytxt = QKeySequence(key).toString()
    if not keytxt or keytxt in ("Ctrl", "Alt", "Shift", "Meta"):
        return None
    return {
        "ctrl": bool(mods & Qt.ControlModifier),
        "alt": bool(mods & Qt.AltModifier),
        "shift": bool(mods & Qt.ShiftModifier),
        "meta": bool(mods & Qt.MetaModifier),
        "key": keytxt.upper(),
    }


def hotkey_row(box, owner):
    """Строка с QKeySequenceEdit для выбора глобального хоткея."""
    from PySide6.QtWidgets import QKeySequenceEdit
    from PySide6.QtGui import QKeySequence
    row = QHBoxLayout()
    row.addWidget(QLabel("клавиша хоткея:"))
    edit = QKeySequenceEdit()
    try:
        edit.setMaximumSequenceLength(1)
    except Exception:
        pass
    hk = owner.cfg.get("hotkey")
    edit.setKeySequence(QKeySequence(core.hotkey_qtstring(hk)))
    lbl = QLabel(core.hotkey_label(hk))
    lbl.setStyleSheet("color:#7dd8d8;")

    def changed(seq):
        d = seq_to_hotkey(seq)
        if d:
            owner.cfg["hotkey"] = core.normalize_hotkey(d)
            core.save_config(owner.cfg)
            owner._register_hotkey()
            lbl.setText(core.hotkey_label(owner.cfg["hotkey"]))

    edit.keySequenceChanged.connect(changed)
    row.addWidget(edit, 1)
    row.addWidget(lbl)
    box.addLayout(row)
    return edit


class Dark(QDialog):
    # доставка результата из фонового потока в GUI-поток
    _run_in_gui = Signal(object)

    def __init__(self, owner, title):
        super().__init__(owner, Qt.WindowStaysOnTopHint | Qt.Dialog)
        self.owner = owner
        self.cfg = owner.cfg
        self.setWindowTitle(title)
        self.setStyleSheet(owner.styleSheet() + "QDialog{background:#141419;}")
        self._run_in_gui.connect(lambda fn: fn())

    def showEvent(self, e):
        # Enter не должен случайно жать первую попавшуюся кнопку диалога
        for b in self.findChildren(QPushButton):
            b.setAutoDefault(False)
            b.setDefault(False)
        super().showEvent(e)

    def keyPressEvent(self, e):
        # Enter вне поля ввода = «Готово»: поля сами съедают свой Enter
        # (сохранившись через editingFinished), а здесь закрываем диалог
        if e.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.accept()
            return
        super().keyPressEvent(e)


class SettingsDialog(Dark):
    def __init__(self, owner):
        super().__init__(owner, "Настройки")
        box = QVBoxLayout(self)
        box.setSpacing(4)

        # --- источник ---
        header(box, "ИСТОЧНИК ЧАТА")
        self.src_group = QButtonGroup(self)
        for val, label in (
            ("addon", "ADDON — аддон Audarma (точно и мгновенно)"),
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
        auto = QCheckBox("Переводить автоматически "
                         "(выкл — оригиналы, перевод по клику на сообщение)")
        auto.setChecked(bool(self.cfg.get("auto_translate", True)))

        def auto_changed(v):
            self.cfg["auto_translate"] = bool(v)
            core.save_config(self.cfg)
            self.owner.set_status(
                "перевод: автоматический" if v
                else "перевод по клику — квота тратится только на нужное")

        auto.toggled.connect(auto_changed)
        box.addWidget(auto)

        hk = QCheckBox("Глобальный хоткей — перевести буфер обмена "
                       "(скопируй текст, жми хоткей, вставь перевод)")
        hk.setChecked(bool(self.cfg.get("clipboard_hotkey", True)))

        def hk_changed(v):
            self.cfg["clipboard_hotkey"] = bool(v)
            core.save_config(self.cfg)
            self.owner._register_hotkey()

        hk.toggled.connect(hk_changed)
        box.addWidget(hk)
        hotkey_row(box, self.owner)
        self._lang_row(box, "переводить чат на:", "incoming_target")
        self._lang_row(box, "свои ответы на:", "outgoing_target")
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
        self._gemini_keys_section(box)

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

        ah = QCheckBox("Прятать верхние кнопки, пока мышь не на окне")
        ah.setChecked(bool(self.cfg.get("autohide_bar", True)))

        def ah_changed(v):
            self.cfg["autohide_bar"] = bool(v)
            core.save_config(self.cfg)
            self.owner._hover_in = None

        ah.toggled.connect(ah_changed)
        box.addWidget(ah)

        ih = QCheckBox("Гасить чат через минуту без новых сообщений "
                       "(оживает при новом или наведении мыши)")
        ih.setChecked(bool(self.cfg.get("idle_hide", False)))

        def ih_changed(v):
            self.cfg["idle_hide"] = bool(v)
            core.save_config(self.cfg)
            if v:
                self.owner.idle_timer.start()
            else:
                self.owner.idle_timer.stop()
                self.owner._show_chat()

        ih.toggled.connect(ih_changed)
        box.addWidget(ih)
        style_btn = QPushButton("Шрифты и подсветка…")
        style_btn.clicked.connect(
            lambda: StyleDialog(self.owner).exec())
        srow2 = QHBoxLayout()
        srow2.addWidget(style_btn)
        srow2.addStretch(1)
        box.addLayout(srow2)

        # --- каналы ---
        header(box, "КАНАЛЫ, ФИЛЬТР И ВКЛАДКИ")
        crow = QHBoxLayout()
        bch = QPushButton("Каналы перевода…")
        bch.clicked.connect(self.owner.open_channels)
        bdg = QPushButton("Данжи и аббревиатуры…")
        bdg.clicked.connect(lambda: DungeonsDialog(self.owner).exec())
        bmt = QPushButton("Фильтр сообщений…")
        bmt.clicked.connect(lambda: MuteDialog(self.owner).exec())
        crow.addWidget(bch)
        crow.addWidget(bdg)
        crow.addWidget(bmt)
        crow.addStretch(1)
        box.addLayout(crow)
        hint = QLabel("Вкладки: «+» добавляет, правый клик по вкладке — её настройки")
        hint.setStyleSheet("color:#666;")
        box.addWidget(hint)

        wiz = QPushButton("↻ Мастер настройки (пошаговый гид)")
        wiz.clicked.connect(lambda: (self.accept(), self.owner.open_wizard()))
        box.addWidget(wiz)

        urow = QHBoxLayout()
        ver = QLabel(f"Audarma {core.APP_VERSION}")
        ver.setStyleSheet("color:#666;")
        urow.addWidget(ver)
        urow.addStretch(1)
        upd = QPushButton("Проверить обновления")
        self._upd_lbl = QLabel("")
        self._upd_lbl.setStyleSheet("color:#7f7f8c;")

        def check():
            self._upd_lbl.setText("проверяю…")

            def work():
                info = core.check_update()

                def apply():
                    if info:
                        self._upd_lbl.setText(f"есть {info['version']}!")
                        self._upd_lbl.setStyleSheet("color:#58c470;")
                        self.owner._show_update(info)
                    else:
                        self._upd_lbl.setText("актуальная версия")
                        self._upd_lbl.setStyleSheet("color:#7f7f8c;")
                self._run_in_gui.emit(apply)

            threading.Thread(target=work, daemon=True).start()

        upd.clicked.connect(check)
        urow.addWidget(self._upd_lbl)
        urow.addWidget(upd)
        box.addLayout(urow)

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

    def _lang_row(self, box, label, cfg_key):
        """Поле языка с автодополнением: принимает код (ru) или название."""
        from PySide6.QtWidgets import QCompleter
        cat = core.language_catalog()
        items = [f"{c} — {n}" for c, n in sorted(cat.items())]
        by_name = {n.lower(): c for c, n in cat.items()}

        row = QHBoxLayout()
        lbl = QLabel(label)
        lbl.setFixedWidth(140)
        row.addWidget(lbl)
        edit = QLineEdit(self.cfg.get(cfg_key, ""))
        edit.setFixedWidth(220)
        comp = QCompleter(items, self)
        comp.setCaseSensitivity(Qt.CaseInsensitive)
        comp.setFilterMode(Qt.MatchContains)
        edit.setCompleter(comp)
        row.addWidget(edit)
        row.addStretch(1)
        box.addLayout(row)

        def save():
            raw = edit.text().strip().lower()
            code = raw.split(" — ")[0].strip() if " — " in raw else raw
            if code not in cat:
                code = by_name.get(code, "")
            if code:
                self.cfg[cfg_key] = code
                core.save_config(self.cfg)
                core.reset_translator_cache()
                edit.setText(code)
                edit.setStyleSheet("")
                if cfg_key == "outgoing_target":
                    self.owner.en_btn.setText(code.upper())
            else:
                edit.setStyleSheet("border: 1px solid #e05555;")

        edit.editingFinished.connect(save)
        comp.activated.connect(lambda _: save())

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

                self._run_in_gui.emit(apply)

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

    # --- пул ключей Gemini ---

    def _gemini_keys_section(self, box):
        hint = QLabel("Gemini ключи (aistudio.google.com/apikey): при лимите "
                      "одного берётся следующий. ~1500 переводов/день на ключ.")
        hint.setStyleSheet("color:#555;")
        box.addWidget(hint)
        self.gem_box = QVBoxLayout()
        box.addLayout(self.gem_box)
        keys = self.cfg.get("gemini_api_keys") or []
        for k in (keys if keys else [""]):
            self._gemini_key_row(k)
        addb = QPushButton("＋ ключ Gemini")
        addb.clicked.connect(lambda: self._gemini_key_row("", focus=True))
        box.addWidget(addb, 0, Qt.AlignLeft)

    def _save_gemini_keys(self):
        keys = []
        for edit in getattr(self, "_gem_edits", []):
            try:
                v = edit.text().strip()
            except RuntimeError:  # виджет удалён
                continue
            if v and v not in keys:
                keys.append(v)
        self.cfg["gemini_api_keys"] = keys
        self.cfg["gemini_api_key"] = keys[0] if keys else ""
        core.save_config(self.cfg)
        core.reset_translator_cache()

    def _gemini_key_row(self, value, focus=False):
        if not hasattr(self, "_gem_edits"):
            self._gem_edits = []
        row = QHBoxLayout()
        lbl = QLabel(f"ключ #{len(self._gem_edits) + 1}:")
        lbl.setFixedWidth(80)
        row.addWidget(lbl)
        edit = QLineEdit(value)
        edit.setEchoMode(QLineEdit.Password)
        edit.editingFinished.connect(self._save_gemini_keys)
        self._gem_edits.append(edit)
        row.addWidget(edit, 1)
        eye = QPushButton("👁")
        eye.setFixedWidth(30)

        def toggle_eye():
            hidden = edit.echoMode() == QLineEdit.Password
            edit.setEchoMode(QLineEdit.Normal if hidden else QLineEdit.Password)

        eye.clicked.connect(toggle_eye)
        row.addWidget(eye)
        result = QLabel("")
        result.setStyleSheet("color:#555;")
        result.setFixedWidth(150)
        check = QPushButton("Проверить")
        check.setStyleSheet(f"background:{ACCENT};")

        def run_check():
            key = edit.text().strip()
            if not key:
                result.setText("введи ключ")
                return
            result.setText("проверяю…")

            def work():
                ok, msg = core.gemini_check_key(key)

                def apply():
                    if ok:
                        self._save_gemini_keys()
                    result.setText(msg if not ok else "ключ рабочий ✓")
                    result.setStyleSheet(
                        "color:#58c470;" if ok else "color:#e05555;")

                self._run_in_gui.emit(apply)

            threading.Thread(target=work, daemon=True).start()

        check.clicked.connect(run_check)
        edit.returnPressed.connect(run_check)
        row.addWidget(check)
        rm = QPushButton("✕")
        rm.setFixedWidth(28)
        rm.setStyleSheet("color:#c66;")

        def remove():
            if edit in self._gem_edits:
                self._gem_edits.remove(edit)
            for i in reversed(range(row.count())):
                w = row.itemAt(i).widget()
                if w:
                    w.deleteLater()
            self.gem_box.removeItem(row)
            self._save_gemini_keys()

        rm.clicked.connect(remove)
        row.addWidget(rm)
        row.addWidget(result)
        self.gem_box.addLayout(row)
        if focus:
            edit.setFocus()


class StyleDialog(Dark):
    """Шрифт, стили типов сообщений и подсветка ключевых слов."""

    def __init__(self, owner):
        super().__init__(owner, "Шрифты и подсветка")
        from PySide6.QtWidgets import QFontComboBox, QColorDialog
        self._QColorDialog = QColorDialog
        self.resize(520, 640)
        box = QVBoxLayout(self)

        header(box, "ШРИФТ")
        frow = QHBoxLayout()
        combo = QFontComboBox()
        from PySide6.QtGui import QFont
        combo.setCurrentFont(QFont(self.cfg.get("font_family", "Segoe UI")))
        combo.currentFontChanged.connect(self._font_family)
        frow.addWidget(combo, 1)
        frow.addWidget(QLabel("размер"))
        spin = QSpinBox()
        spin.setRange(8, 24)
        spin.setValue(int(self.cfg.get("font_size", 11)))
        spin.valueChanged.connect(self._font_size)
        frow.addWidget(spin)
        box.addLayout(frow)

        header(box, "ТИПЫ СООБЩЕНИЙ: ЦВЕТ И НАЧЕРТАНИЕ")
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.NoFrame)
        inner = QWidget()
        grid = QVBoxLayout(inner)
        grid.setSpacing(2)
        area.setWidget(inner)
        box.addWidget(area, 1)

        for key, label in core.CHANNEL_TYPES:
            row = QHBoxLayout()
            lbl = QLabel(label)
            lbl.setFixedWidth(200)
            lbl.setStyleSheet(
                f"color:{self.cfg['chat_colors'].get(key, '#ccc')};")
            row.addWidget(lbl)
            cbtn = QPushButton()
            cbtn.setFixedSize(46, 20)
            cbtn.setStyleSheet(
                f"background:{self.cfg['chat_colors'].get(key)};"
                "border-radius:3px;")
            cbtn.clicked.connect(
                lambda _, k=key, b=cbtn, l=lbl: self._pick_color(k, b, l))
            row.addWidget(cbtn)
            st = self.cfg["chat_styles"].get(key, {})
            bold = QCheckBox("жирный")
            bold.setChecked(bool(st.get("bold")))
            bold.toggled.connect(
                lambda on, k=key: self._set_style(k, "bold", on))
            row.addWidget(bold)
            ital = QCheckBox("курсив")
            ital.setChecked(bool(st.get("italic")))
            ital.toggled.connect(
                lambda on, k=key: self._set_style(k, "italic", on))
            row.addWidget(ital)
            row.addStretch(1)
            grid.addLayout(row)

        header(box, "ПОДСВЕТКА КЛЮЧЕВЫХ СЛОВ")
        hint = QLabel("слова через запятую; совпадения показываются цветным бейджем")
        hint.setStyleSheet("color:#666;")
        box.addWidget(hint)
        self.hl_box = QVBoxLayout()
        box.addLayout(self.hl_box)
        for rule in self.cfg["highlights"]:
            self._add_rule_row(rule)
        addb = QPushButton("＋ правило")
        addb.clicked.connect(
            lambda: self._add_rule_row({"words": [], "color": "#ffd54a"},
                                       new=True))
        box.addWidget(addb, 0, Qt.AlignLeft)

        done = QPushButton("Готово")
        done.clicked.connect(self.accept)
        box.addWidget(done, 0, Qt.AlignCenter)


    def _font_family(self, font):
        self.cfg["font_family"] = font.family()
        core.save_config(self.cfg)
        self.owner.rerender(keep_scroll=True)

    def _font_size(self, v):
        self.cfg["font_size"] = int(v)
        core.save_config(self.cfg)
        for view in self.owner.views:
            view.refresh_icons()
        self.owner.rerender(keep_scroll=True)

    # --- типы ---

    def _pick_color(self, key, btn, lbl):
        from PySide6.QtGui import QColor
        c = self._QColorDialog.getColor(
            QColor(self.cfg["chat_colors"].get(key, "#ffffff")), self)
        if not c.isValid():
            return
        self.cfg["chat_colors"][key] = c.name()
        core.save_config(self.cfg)
        btn.setStyleSheet(f"background:{c.name()}; border-radius:3px;")
        lbl.setStyleSheet(f"color:{c.name()};")
        self.owner.rerender(keep_scroll=True)

    def _set_style(self, key, prop, on):
        st = self.cfg["chat_styles"].setdefault(
            key, {"bold": False, "italic": False})
        st[prop] = bool(on)
        core.save_config(self.cfg)
        self.owner.rerender(keep_scroll=True)

    # --- подсветка ---

    def _add_rule_row(self, rule, new=False):
        if new:
            self.cfg["highlights"].append(rule)
            core.save_config(self.cfg)
        row = QHBoxLayout()
        edit = QLineEdit(", ".join(rule.get("words", [])))
        edit.setPlaceholderText("слова через запятую (ник, lf healer, санвелл...)")

        def save_words():
            rule["words"] = [w.strip() for w in edit.text().split(",")
                             if w.strip()]
            core.save_config(self.cfg)
            self.owner._hl_key = None
            self.owner.rerender(keep_scroll=True)

        edit.editingFinished.connect(save_words)
        row.addWidget(edit, 1)
        cbtn = QPushButton()
        cbtn.setFixedSize(46, 20)
        cbtn.setStyleSheet(
            f"background:{rule.get('color', '#ffd54a')}; border-radius:3px;")

        def pick():
            from PySide6.QtGui import QColor
            c = self._QColorDialog.getColor(
                QColor(rule.get("color", "#ffd54a")), self)
            if c.isValid():
                rule["color"] = c.name()
                core.save_config(self.cfg)
                cbtn.setStyleSheet(
                    f"background:{c.name()}; border-radius:3px;")
                self.owner._hl_key = None
                self.owner.rerender(keep_scroll=True)

        cbtn.clicked.connect(pick)
        row.addWidget(cbtn)
        rm = QPushButton("✕")
        rm.setFixedWidth(28)
        rm.setStyleSheet("color:#c66;")

        def remove():
            if rule in self.cfg["highlights"]:
                self.cfg["highlights"].remove(rule)
                core.save_config(self.cfg)
                self.owner._hl_key = None
                self.owner.rerender(keep_scroll=True)
            for i in reversed(range(row.count())):
                w = row.itemAt(i).widget()
                if w:
                    w.deleteLater()
            self.hl_box.removeItem(row)

        rm.clicked.connect(remove)
        row.addWidget(rm)
        self.hl_box.addLayout(row)


class MuteDialog(Dark):
    """Фильтр сообщений: правила слов, точное совпадение — скрыть."""

    def __init__(self, owner):
        super().__init__(owner, "Фильтр сообщений")
        self.resize(460, 380)
        box = QVBoxLayout(self)

        self.enabled = QCheckBox("Фильтр включён (кнопка-воронка на панели)")
        self.enabled.setChecked(bool(self.cfg.get("mutes_enabled", True)))

        def toggle_enabled(v):
            self.cfg["mutes_enabled"] = bool(v)
            core.save_config(self.cfg)
            self.owner.mute_btn.setChecked(bool(v))
            self.owner.rerender(keep_scroll=True)

        self.enabled.toggled.connect(toggle_enabled)
        box.addWidget(self.enabled)

        hint = QLabel("Точное совпадение слова (включая ник отправителя) — "
                      "сообщение скрывается ещё до перевода.\n"
                      "Действует на новые сообщения. Галочка слева — "
                      "правило активно.")
        hint.setStyleSheet("color:#666;")
        box.addWidget(hint)

        self.mute_box = QVBoxLayout()
        box.addLayout(self.mute_box)
        for rule in self.cfg["mutes"]:
            self._add_mute_row(rule)
        def add_rule():
            self._add_mute_row({"words": [], "on": True}, new=True)
            self._enable_filter()  # добавил правило — фильтр сразу активен

        maddb = QPushButton("＋ правило")
        maddb.clicked.connect(add_rule)
        box.addWidget(maddb, 0, Qt.AlignLeft)
        box.addStretch(1)

    def _enable_filter(self):
        if not self.cfg.get("mutes_enabled", True):
            self.cfg["mutes_enabled"] = True
            core.save_config(self.cfg)
            self.enabled.setChecked(True)
            self.owner.mute_btn.setChecked(True)
            self.owner.rerender(keep_scroll=True)

        done = QPushButton("Готово")
        done.clicked.connect(self.accept)
        box.addWidget(done, 0, Qt.AlignCenter)

    def _add_mute_row(self, rule, new=False):
        if new:
            self.cfg["mutes"].append(rule)
            core.save_config(self.cfg)
        row = QHBoxLayout()
        on = QCheckBox()
        on.setChecked(bool(rule.get("on", True)))
        on.setToolTip("правило активно")

        def save_on(v):
            rule["on"] = bool(v)
            core.save_config(self.cfg)
            self.owner.rerender(keep_scroll=True)

        on.toggled.connect(save_on)
        row.addWidget(on)
        edit = QLineEdit(", ".join(rule.get("words", [])))
        edit.setPlaceholderText(
            "слова через запятую (wts, gold, имя спамера...)")

        def save_words():
            rule["words"] = [w.strip() for w in edit.text().split(",")
                             if w.strip()]
            core.save_config(self.cfg)
            if rule["words"]:
                self._enable_filter()  # ввёл слова — включаем фильтр
            self.owner.rerender(keep_scroll=True)

        edit.editingFinished.connect(save_words)
        row.addWidget(edit, 1)
        rm = QPushButton("✕")
        rm.setFixedWidth(28)
        rm.setStyleSheet("color:#c66;")

        def remove():
            if rule in self.cfg["mutes"]:
                self.cfg["mutes"].remove(rule)
                core.save_config(self.cfg)
                self.owner.rerender(keep_scroll=True)
            for i in reversed(range(row.count())):
                w = row.itemAt(i).widget()
                if w:
                    w.deleteLater()
            self.mute_box.removeItem(row)

        rm.clicked.connect(remove)
        row.addWidget(rm)
        self.mute_box.addLayout(row)

    # --- шрифт ---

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
        self.name_edit.returnPressed.connect(self.accept)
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
