# -*- coding: utf-8 -*-
"""Пошаговый мастер настройки (гид) для Qt-версии."""

import threading

import wow_translator as core

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QRadioButton, QButtonGroup, QSpinBox, QStackedWidget,
    QVBoxLayout, QWidget,
)

ACCENT = "#4a5db0"
WOW_DEFAULT = r"C:\Program Files (x86)\World of Warcraft"


def link_button(text, url):
    b = QPushButton(text)
    b.setStyleSheet("background:#2a3a5a;")
    b.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(url)))
    return b


class Wizard(QDialog):
    _run_in_gui = Signal(object)

    def __init__(self, owner):
        super().__init__(owner, Qt.WindowStaysOnTopHint | Qt.Dialog)
        self.owner = owner
        self.cfg = owner.cfg
        self.setWindowTitle("Мастер настройки")
        self.setStyleSheet(owner.styleSheet() + "QDialog{background:#141419;}")
        self.resize(560, 560)
        self._run_in_gui.connect(lambda fn: fn())

        root = QVBoxLayout(self)
        self.title = QLabel()
        self.title.setStyleSheet("font-size:14pt;color:#e8e8ee;margin:4px 0;")
        root.addWidget(self.title)
        self.step_hint = QLabel()
        self.step_hint.setStyleSheet("color:#7f7f8c;")
        root.addWidget(self.step_hint)
        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        line.setStyleSheet("background:#26262e;max-height:1px;")
        root.addWidget(line)

        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)

        self.steps = [
            ("Шаг 1 из 5 · Источник чата", self._step_source),
            ("Шаг 2 из 5 · Переводчик", self._step_translator),
            ("Шаг 3 из 5 · Фильтр сообщений", self._step_filter),
            ("Шаг 4 из 5 · Вид", self._step_view),
            ("Шаг 5 из 5 · Прочее", self._step_other),
        ]
        for _, builder in self.steps:
            page = QWidget()
            builder(QVBoxLayout(page))
            self.stack.addWidget(page)

        nav = QHBoxLayout()
        self.back_btn = QPushButton("← Назад")
        self.back_btn.clicked.connect(self._back)
        self.skip_btn = QPushButton("Пропустить мастер")
        self.skip_btn.setStyleSheet("background:transparent;color:#777;")
        self.skip_btn.clicked.connect(self._finish)
        self.next_btn = QPushButton("Далее →")
        self.next_btn.setStyleSheet(f"background:{ACCENT};padding:6px 16px;")
        self.next_btn.clicked.connect(self._next)
        nav.addWidget(self.back_btn)
        nav.addWidget(self.skip_btn)
        nav.addStretch(1)
        nav.addWidget(self.next_btn)
        root.addLayout(nav)

        self._idx = 0
        self._show_step(0)

    # ---------- навигация ----------

    def _show_step(self, i):
        self._idx = max(0, min(i, len(self.steps) - 1))
        self.stack.setCurrentIndex(self._idx)
        self.title.setText(self.steps[self._idx][0])
        self.back_btn.setEnabled(self._idx > 0)
        last = self._idx == len(self.steps) - 1
        self.next_btn.setText("Готово" if last else "Далее →")

    def _next(self):
        if self._idx == len(self.steps) - 1:
            self._finish()
        else:
            self._show_step(self._idx + 1)

    def _back(self):
        self._show_step(self._idx - 1)

    def _finish(self):
        self.cfg["wizard_done"] = True
        core.save_config(self.cfg)
        self.owner._apply_source()
        self.owner._register_hotkey()
        self.owner.rerender(keep_scroll=True)
        self.accept()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Return, Qt.Key_Enter):
            self._next()
            return
        super().keyPressEvent(e)

    # ---------- шаг 1: источник ----------

    def _step_source(self, box):
        self.step_hint.setText("Откуда брать текст чата")
        box.addWidget(QLabel(
            "Как переводчик получает сообщения из игры:"))
        self.src_group = QButtonGroup(self)
        opts = [
            ("addon", "Аддон Audarma — точно и мгновенно  ★ рекомендуется"),
            ("ocr", "OCR — распознавание области экрана (без аддона)"),
            ("log", "Чат-лог WoWChatLog.txt (в игре /chatlog, может запаздывать)"),
        ]
        for val, label in opts:
            rb = QRadioButton(label)
            rb.setChecked(self.cfg.get("source", "addon") == val)
            rb.toggled.connect(lambda on, v=val: on and self._pick_source(v))
            self.src_group.addButton(rb)
            box.addWidget(rb)

        # блок аддона
        self.addon_box = QVBoxLayout()
        ah = QLabel("Установи аддон в папку игры и перезапусти WoW:")
        ah.setStyleSheet("color:#888;margin-top:6px;")
        self.addon_box.addWidget(ah)
        arow = QHBoxLayout()
        inst = QPushButton("Установить аддон…")
        inst.setStyleSheet(f"background:{ACCENT};")
        inst.clicked.connect(self._install_addon)
        arow.addWidget(inst)
        arow.addStretch(1)
        self.addon_box.addLayout(arow)
        self.addon_status = QLabel("")
        self.addon_status.setStyleSheet("color:#7f7f8c;")
        self.addon_status.setWordWrap(True)
        self.addon_box.addWidget(self.addon_status)
        box.addLayout(self.addon_box)

        # блок OCR/лог
        self.ocr_btn = QPushButton("Выбрать область чата (для OCR)…")
        self.ocr_btn.clicked.connect(self.owner.pick_region)
        box.addWidget(self.ocr_btn)
        self.log_btn = QPushButton("Выбрать файл WoWChatLog.txt (для Чат)…")
        self.log_btn.clicked.connect(self.owner.choose_log)
        box.addWidget(self.log_btn)
        box.addStretch(1)
        self._pick_source(self.cfg.get("source", "addon"))

    def _pick_source(self, val):
        self.cfg["source"] = val
        core.save_config(self.cfg)
        is_addon = val == "addon"
        for i in range(self.addon_box.count()):
            w = self.addon_box.itemAt(i)
            if w.widget():
                w.widget().setVisible(is_addon)
            elif w.layout():
                for j in range(w.layout().count()):
                    if w.layout().itemAt(j).widget():
                        w.layout().itemAt(j).widget().setVisible(is_addon)
        self.ocr_btn.setVisible(val == "ocr")
        self.log_btn.setVisible(val == "log")

    def _install_addon(self):
        start = WOW_DEFAULT if core.os.path.isdir(WOW_DEFAULT) else ""
        folder = QFileDialog.getExistingDirectory(
            self, "Папка World of Warcraft (или Interface\\AddOns)", start)
        if not folder:
            return
        targets = core.find_addon_targets(folder)
        if not targets:
            self.addon_status.setText(
                "не нашёл Interface\\AddOns — выбери папку игры или саму AddOns")
            self.addon_status.setStyleSheet("color:#e05555;")
            return
        try:
            done = [str(core.install_addon(t)) for t in targets]
        except Exception as e:
            self.addon_status.setText(f"ошибка установки: {e}")
            self.addon_status.setStyleSheet("color:#e05555;")
            return
        self.addon_status.setText(
            "установлено:\n" + "\n".join(done)
            + "\n\nПерезапусти WoW полностью (не /reload).")
        self.addon_status.setStyleSheet("color:#58c470;")

    # ---------- шаг 2: переводчик ----------

    def _step_translator(self, box):
        self.step_hint.setText("Чем переводить")
        note = QLabel(
            "Общий чат по умолчанию переводится через Google (бесплатно, без "
            "лимитов). Переводчик отдельной вкладки меняется правым кликом по "
            "ней — но вешать Gemini на людный канал не стоит: лимит одного "
            "ключа ~1500 сообщений в сутки.")
        note.setWordWrap(True)
        note.setStyleSheet(
            "background:#2a2f1a;color:#d8c98a;border:1px solid #4a4420;"
            "border-radius:5px;padding:7px;margin-bottom:4px;")
        box.addWidget(note)
        self.tr_group = QButtonGroup(self)
        for val, label in (
            ("google", "Google Translate — быстро, без ключа"),
            ("deepl", "DeepL — точнее, нужен API-ключ"),
            ("gemini", "Gemini — нейроперевод с WoW-промптом  ★ рекомендуется"),
        ):
            rb = QRadioButton(label)
            rb.setChecked(self.cfg.get("translator", "google") == val)
            rb.toggled.connect(lambda on, v=val: on and self._pick_tr(v))
            self.tr_group.addButton(rb)
            box.addWidget(rb)

        # DeepL
        self.deepl_box = QWidget()
        db = QVBoxLayout(self.deepl_box)
        db.setContentsMargins(16, 4, 0, 4)
        drow = QHBoxLayout()
        drow.addWidget(QLabel("ключ:"))
        self.deepl_edit = QLineEdit(self.cfg.get("deepl_api_key", ""))
        self.deepl_edit.setEchoMode(QLineEdit.Password)
        drow.addWidget(self.deepl_edit, 1)
        dchk = QPushButton("Проверить")
        dchk.clicked.connect(self._check_deepl)
        drow.addWidget(dchk)
        db.addLayout(drow)
        db.addWidget(link_button("Получить ключ DeepL (бесплатно)",
                                 "https://www.deepl.com/pro-api"))
        self.deepl_status = QLabel("")
        self.deepl_status.setStyleSheet("color:#7f7f8c;")
        db.addWidget(self.deepl_status)
        box.addWidget(self.deepl_box)

        # Gemini
        self.gemini_box = QWidget()
        gb = QVBoxLayout(self.gemini_box)
        gb.setContentsMargins(16, 4, 0, 4)
        gb.addWidget(QLabel(
            "Можно добавить несколько бесплатных ключей — при лимите одного "
            "берётся следующий (~1500 переводов/день на ключ)."))
        self.gem_edits = []
        keys = self.cfg.get("gemini_api_keys") or [""]
        for k in keys:
            self._gem_key_field(gb, k)
        addk = QPushButton("＋ ещё ключ")
        addk.clicked.connect(lambda: self._gem_key_field(gb, "", focus=True))
        gb.addWidget(addk, 0, Qt.AlignLeft)
        gb.addWidget(link_button("Получить ключ Gemini (бесплатно)",
                                 "https://aistudio.google.com/apikey"))
        self.gemini_status = QLabel("")
        self.gemini_status.setStyleSheet("color:#7f7f8c;")
        gb.addWidget(self.gemini_status)
        self._gem_addk_layout = gb
        box.addWidget(self.gemini_box)
        box.addStretch(1)
        self._pick_tr(self.cfg.get("translator", "google"))

    def _gem_key_field(self, layout, value, focus=False):
        row = QHBoxLayout()
        row.addWidget(QLabel(f"ключ {len(self.gem_edits) + 1}:"))
        edit = QLineEdit(value)
        edit.setEchoMode(QLineEdit.Password)
        edit.editingFinished.connect(self._save_gem_keys)
        self.gem_edits.append(edit)
        row.addWidget(edit, 1)
        chk = QPushButton("Проверить")
        chk.clicked.connect(lambda: self._check_gemini(edit))
        row.addWidget(chk)
        # вставляем перед кнопкой "+ ещё ключ" (последние 3 элемента)
        layout.insertLayout(max(1, layout.count() - 3), row)
        if focus:
            edit.setFocus()

    def _save_gem_keys(self):
        keys = []
        for e in self.gem_edits:
            try:
                v = e.text().strip()
            except RuntimeError:
                continue
            if v and v not in keys:
                keys.append(v)
        self.cfg["gemini_api_keys"] = keys
        self.cfg["gemini_api_key"] = keys[0] if keys else ""
        core.save_config(self.cfg)
        core.reset_translator_cache()

    def _pick_tr(self, val):
        self.cfg["translator"] = val
        core.save_config(self.cfg)
        core.reset_translator_cache()
        self.deepl_box.setVisible(val == "deepl")
        self.gemini_box.setVisible(val == "gemini")

    def _check_deepl(self):
        key = self.deepl_edit.text().strip()
        if not key:
            self.deepl_status.setText("введи ключ")
            return
        self.deepl_status.setText("проверяю…")
        self.cfg["deepl_api_key"] = key
        core.save_config(self.cfg)

        def work():
            ok, host, msg = core.deepl_check_key(key)

            def apply():
                if ok:
                    self.cfg["deepl_endpoint"] = host
                    core.save_config(self.cfg)
                    core.reset_translator_cache()
                self.deepl_status.setText(msg)
                self.deepl_status.setStyleSheet(
                    "color:#58c470;" if ok else "color:#e05555;")
            self._run_in_gui.emit(apply)

        threading.Thread(target=work, daemon=True).start()

    def _check_gemini(self, edit):
        key = edit.text().strip()
        if not key:
            self.gemini_status.setText("введи ключ")
            return
        self.gemini_status.setText("проверяю…")
        self._save_gem_keys()

        def work():
            ok, msg = core.gemini_check_key(key)

            def apply():
                self.gemini_status.setText(msg if not ok else "ключ рабочий ✓")
                self.gemini_status.setStyleSheet(
                    "color:#58c470;" if ok else "color:#e05555;")
            self._run_in_gui.emit(apply)

        threading.Thread(target=work, daemon=True).start()

    # ---------- шаг 3: фильтр ----------

    def _step_filter(self, box):
        self.step_hint.setText("Что скрывать и что выделять")
        box.addWidget(QLabel(
            "Скрывать сообщения со словами (через запятую) — спам, боты и т.п.:"))
        muted = ", ".join(
            w for r in self.cfg.get("mutes", []) for w in r.get("words", []))
        self.mute_edit = QLineEdit(muted)
        self.mute_edit.setPlaceholderText("wts, gold, boost, layer…")
        self.mute_edit.editingFinished.connect(self._save_filter)
        box.addWidget(self.mute_edit)

        box.addWidget(QLabel(
            "Подсвечивать сообщения со словами (свой ник, важное):"))
        hl = ", ".join(
            w for r in self.cfg.get("highlights", []) for w in r.get("words", []))
        self.hl_edit = QLineEdit(hl)
        self.hl_edit.setPlaceholderText("твой ник, lf healer, санвелл…")
        self.hl_edit.editingFinished.connect(self._save_filter)
        box.addWidget(self.hl_edit)
        note = QLabel("Позже правила можно тонко настроить кнопкой «Фильтр "
                      "сообщений» и «Шрифты и подсветка» в настройках.")
        note.setStyleSheet("color:#666;")
        note.setWordWrap(True)
        box.addWidget(note)
        box.addStretch(1)

    def _save_filter(self):
        muted = [w.strip() for w in self.mute_edit.text().split(",") if w.strip()]
        self.cfg["mutes"] = [{"words": muted, "on": True}] if muted else []
        self.cfg["mutes_enabled"] = bool(muted)
        self.owner.mute_btn.setChecked(bool(muted))
        hl = [w.strip() for w in self.hl_edit.text().split(",") if w.strip()]
        self.cfg["highlights"] = (
            [{"words": hl, "color": "#ffd54a"}] if hl else [])
        core.save_config(self.cfg)
        self.owner._hl_key = None
        self.owner.rerender(keep_scroll=True)

    # ---------- шаг 4: вид ----------

    def _step_view(self, box):
        self.step_hint.setText("Внешний вид")
        frow = QHBoxLayout()
        frow.addWidget(QLabel("размер шрифта:"))
        spin = QSpinBox()
        spin.setRange(8, 24)
        spin.setValue(int(self.cfg.get("font_size", 11)))

        def font_changed(v):
            self.cfg["font_size"] = int(v)
            core.save_config(self.cfg)
            for view in self.owner.views:
                view.refresh_icons()
            self.owner.rerender(keep_scroll=True)

        spin.valueChanged.connect(font_changed)
        frow.addWidget(spin)
        frow.addStretch(1)
        box.addLayout(frow)

        self._check(box, "Показывать оригинал над переводом", "show_original")
        self._check(box, "Прятать кнопки и вкладки, пока мышь не на окне",
                    "autohide_bar")
        self._check(box, "Гасить чат через минуту без новых сообщений",
                    "idle_hide")
        box.addStretch(1)

    def _check(self, box, text, key, on_change=None):
        cb = QCheckBox(text)
        cb.setChecked(bool(self.cfg.get(key)))

        def changed(v):
            self.cfg[key] = bool(v)
            core.save_config(self.cfg)
            self.owner.rerender(keep_scroll=True)
            if on_change:
                on_change(bool(v))

        cb.toggled.connect(changed)
        box.addWidget(cb)
        return cb

    # ---------- шаг 5: прочее ----------

    def _step_other(self, box):
        self.step_hint.setText("Остальное")
        self._check(box, "Переводить автоматически "
                    "(выкл — оригиналы, перевод по клику)", "auto_translate")
        self._check(box, "Глобальный хоткей — перевести буфер обмена",
                    "clipboard_hotkey",
                    on_change=lambda v: self.owner._register_hotkey())
        from wow_translator_qt_dialogs import hotkey_row
        hotkey_row(box, self.owner)

        # вкладки
        tnote = QLabel(
            "Вкладки фильтруют чат по каналам. У каждой вкладки по умолчанию "
            "переводчик Google; для отдельной вкладки (рейд, личка) можно "
            "включить Gemini правым кликом по ней — там качество важнее, а "
            "сообщений мало.")
        tnote.setWordWrap(True)
        tnote.setStyleSheet("color:#7f7f8c;margin-top:6px;")
        box.addWidget(tnote)
        trow = QHBoxLayout()
        addtab = QPushButton("＋ Создать вкладку…")
        addtab.setStyleSheet(f"background:{ACCENT};")
        addtab.clicked.connect(self.owner.add_tab)
        trow.addWidget(addtab)
        trow.addStretch(1)
        box.addLayout(trow)

        box.addWidget(QLabel("Язык перевода чата (код: ru, en, de…):"))
        lrow = QHBoxLayout()
        self.in_lang = QLineEdit(self.cfg.get("incoming_target", "ru"))
        self.in_lang.setFixedWidth(80)
        self.in_lang.editingFinished.connect(
            lambda: self._save_lang("incoming_target", self.in_lang))
        lrow.addWidget(QLabel("чат на:"))
        lrow.addWidget(self.in_lang)
        self.out_lang = QLineEdit(self.cfg.get("outgoing_target", "en"))
        self.out_lang.setFixedWidth(80)
        self.out_lang.editingFinished.connect(
            lambda: self._save_lang("outgoing_target", self.out_lang))
        lrow.addWidget(QLabel("свои ответы на:"))
        lrow.addWidget(self.out_lang)
        lrow.addStretch(1)
        box.addLayout(lrow)

        done = QLabel("\nГотово! Все настройки всегда доступны по кнопке-"
                      "шестерёнке. Мастер можно открыть снова оттуда же.")
        done.setStyleSheet("color:#7f7f8c;")
        done.setWordWrap(True)
        box.addWidget(done)
        box.addStretch(1)

    def _save_lang(self, key, edit):
        code = edit.text().strip().lower()
        cat = core.language_catalog()
        if code in cat:
            self.cfg[key] = code
            core.save_config(self.cfg)
            core.reset_translator_cache()
            if key == "outgoing_target":
                self.owner.en_btn.setText(code.upper())
            edit.setStyleSheet("")
        else:
            edit.setStyleSheet("border:1px solid #e05555;")
