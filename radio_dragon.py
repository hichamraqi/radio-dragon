#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""راديو التنين — مشغل إذاعات إنترنت صغير لـ Windows، مصمم لقارئ الشاشة NVDA.

الواجهة الرئيسية: قائمة المحطات وسطر حالة فقط.
كل شيء آخر في قائمة السياق (مفتاح القائمة أو Shift+F10) وفي شريط القوائم.
"""

import json
import logging
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request

from PyQt5.QtCore import QObject, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QFont, QIcon, QKeySequence
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QAction,
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

import countries_ar
import devicevolume as devicevolume_mod
import radio_engine
import volume as volume_mod

APP_NAME = "راديو التنين"
APP_ID = "RadioDragon"
USER_AGENT = "RadioDragon/1.0"
MIRRORS = [
    "https://de1.api.radio-browser.info",
    "https://at1.api.radio-browser.info",
    "https://nl1.api.radio-browser.info",
    "https://all.api.radio-browser.info",
]
SUPPORTED_CODECS = ("mp3", "ogg", "vorbis")


def app_dir():
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    path = os.path.join(base, APP_ID)
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        pass
    return path


CONFIG_DIR = app_dir()
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
LOG_PATH = os.path.join(CONFIG_DIR, "radio.log")
COUNTRIES_CACHE = os.path.join(CONFIG_DIR, "countries.json")


def recordings_dir():
    base = os.path.join(os.path.expanduser("~"), "Music", APP_ID)
    try:
        os.makedirs(base, exist_ok=True)
    except Exception:
        pass
    return base


def setup_logging():
    try:
        logging.basicConfig(
            filename=LOG_PATH,
            level=logging.INFO,
            format="%(asctime)s  %(levelname)s  %(message)s",
            encoding="utf-8",
        )
    except Exception:
        pass


def log(message):
    logging.info(message)


def load_config():
    defaults = {
        "country": "MA",
        "device": "",
        "prebuffer": 5,
        "favorites": [],
        "last_station": None,
        "view": "country",
    }
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            defaults.update(data)
    except Exception:
        pass
    return defaults


def save_config(cfg):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, ensure_ascii=False, indent=2)
    except Exception as exc:
        log("تعذر حفظ الإعدادات: %s" % exc)


def api_get(path, params=None, timeout=20):
    query = ("?" + urllib.parse.urlencode(params)) if params else ""
    last = None
    for base in MIRRORS:
        try:
            req = urllib.request.Request(base + path + query, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8", "replace"))
        except Exception as exc:
            last = exc
    raise IOError("تعذر الوصول إلى دليل المحطات (%s)" % last)


def supported_codec(station):
    codec = (station.get("codec") or "").strip().lower()
    if codec in SUPPORTED_CODECS:
        return True
    url = (station.get("url_resolved") or "").lower()
    if not codec:
        return url.endswith(".mp3") or url.endswith(".ogg")
    return False


def normalize_station(raw):
    return {
        "name": (raw.get("name") or "بدون اسم").strip(),
        "url_resolved": raw.get("url_resolved") or raw.get("url") or "",
        "codec": (raw.get("codec") or "").strip(),
        "bitrate": raw.get("bitrate") or 0,
        "country": raw.get("country") or "",
        "countrycode": raw.get("countrycode") or "",
        "tags": raw.get("tags") or "",
        "homepage": raw.get("homepage") or "",
        "votes": raw.get("votes") or 0,
        "language": raw.get("language") or "",
        "stationuuid": raw.get("stationuuid") or "",
    }


def fetch_countries(force=False):
    if not force:
        try:
            if time.time() - os.path.getmtime(COUNTRIES_CACHE) < 7 * 86400:
                with open(COUNTRIES_CACHE, "r", encoding="utf-8") as fh:
                    return json.load(fh)
        except Exception:
            pass
    raw = api_get("/json/countries", {"hidebroken": "true"})
    out = []
    for item in raw:
        code = (item.get("iso_3166_1") or "").upper()
        if len(code) != 2:
            continue
        out.append({
            "code": code,
            "name": item.get("name") or code,
            "arabic": countries_ar.AR.get(code, item.get("name") or code),
            "count": item.get("stationcount") or 0,
        })
    out.sort(key=lambda c: c["arabic"])
    try:
        with open(COUNTRIES_CACHE, "w", encoding="utf-8") as fh:
            json.dump(out, fh, ensure_ascii=False)
    except Exception:
        pass
    return out


def fetch_stations(country_code):
    raw = api_get("/json/stations/search", {
        "countrycode": country_code,
        "hidebroken": "true",
        "order": "clickcount",
        "reverse": "true",
        "limit": "600",
    })
    good = []
    for item in raw:
        if item.get("hls"):
            continue
        url = (item.get("url_resolved") or "").lower()
        if not url.startswith("http"):
            continue
        if not supported_codec(item):
            continue
        good.append(normalize_station(item))
    return good


def parse_played(body):
    """يستخرج عناوين الأغاني من صفحة played.html أو من status-json.xsl."""
    titles = []
    if '"icestats"' in body or '"source"' in body:
        try:
            data = json.loads(body)
            src = (data.get("icestats") or {}).get("source")
            items = src if isinstance(src, list) else [src]
            for item in items:
                if isinstance(item, dict) and item.get("title"):
                    titles.append(str(item["title"]).strip())
            return titles
        except Exception:
            pass
    cells = re.findall(r"<td[^>]*>(.*?)</td>", body, re.S | re.I)
    cells = [re.sub(r"<[^>]+>", " ", c).strip() for c in cells]
    cells = [re.sub(r"\s+", " ", c) for c in cells]
    clock = re.compile(r"^\d{1,2}:\d{2}(:\d{2})?$")
    for i, cell in enumerate(cells):
        if clock.match(cell) and i + 1 < len(cells) and cells[i + 1]:
            titles.append(cells[i + 1])
    if not titles:
        for cell in cells:
            if 3 < len(cell) < 200 and " - " in cell:
                titles.append(cell)
    return titles[:40]


def fetch_station_played(station, timeout=6):
    """محاولة قراءة قائمة التشغيل التي تنشرها المحطة نفسها، إن كانت تنشرها."""
    url = station.get("url_resolved") or ""
    parts = urllib.parse.urlsplit(url)
    if not parts.scheme or not parts.netloc:
        return []
    base = "%s://%s" % (parts.scheme, parts.netloc)
    for path in ("/played.html", "/played", "/status-json.xsl", "/status-json"):
        try:
            req = urllib.request.Request(base + path, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read(300000).decode("utf-8", "replace")
        except Exception:
            continue
        titles = parse_played(body)
        if titles:
            return titles
    return []


class Speaker:
    """نطق قصير عبر NVDA إن كان متاحاً؛ وإلا يعتمد على الواجهة نفسها."""

    def __init__(self):
        self.dll = None
        self.ctypes = None
        try:
            import ctypes
            import glob

            self.ctypes = ctypes
            roots = [
                os.environ.get("ProgramFiles", r"C:\Program Files"),
                os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                os.environ.get("SystemRoot", r"C:\Windows"),
            ]
            candidates = []
            for root in roots:
                if not root:
                    continue
                candidates.append(os.path.join(root, "NVDA", "nvdaControllerClient64.dll"))
                candidates.extend(glob.glob(os.path.join(root, "NVDA", "**", "nvdaControllerClient64.dll"), recursive=True))
                candidates.extend(glob.glob(os.path.join(root, "NVDA", "**", "nvdaControllerClient.dll"), recursive=True))
            for path in candidates:
                try:
                    dll = ctypes.windll.LoadLibrary(path)
                    if dll.nvdaController_testIfRunning() == 0:
                        self.dll = dll
                        log("NVDA controller client: %s" % path)
                        break
                except Exception:
                    continue
        except Exception:
            self.dll = None

    def speak(self, text):
        if not self.dll or not text:
            return
        try:
            self.dll.nvdaController_speakText(self.ctypes.c_wchar_p(text))
        except Exception:
            self.dll = None


class Bridge(QObject):
    status = pyqtSignal(str)
    now_playing = pyqtSignal(str)
    stats = pyqtSignal(int, int)
    stations = pyqtSignal(str, object, str)
    countries = pyqtSignal(object, str)
    devices = pyqtSignal(object, str)
    played = pyqtSignal(object)
    audio_started = pyqtSignal()
    announce = pyqtSignal(str)
    logline = pyqtSignal(str)


class ReadOnlyTextView(QPlainTextEdit):
    """نص للقراءة فقط: Tab و Shift+Tab يخرجان منه، ولا يحبسان التركيز داخله."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setTabChangesFocus(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setLineWrapMode(QPlainTextEdit.WidgetWidth)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Tab, Qt.Key_Backtab):
            back = (event.key() == Qt.Key_Backtab) or bool(event.modifiers() & Qt.ShiftModifier)
            self.focusNextPrevChild(not back)
            event.accept()
            return
        super().keyPressEvent(event)


class StationList(QListWidget):
    playRequested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setTabKeyNavigation(False)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.playRequested.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class PickDialog(QDialog):
    """قائمة اختيار واحدة: تصفية بالكتابة ثم Enter."""

    def __init__(self, parent, title, prompt, rows, current_key=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setLayoutDirection(Qt.RightToLeft)
        self.resize(560, 520)
        self._rows = rows
        layout = QVBoxLayout(self)
        label = QLabel(prompt, self)
        label.setAccessibleName(prompt)
        layout.addWidget(label)
        self.filter = QLineEdit(self)
        self.filter.setAccessibleName("تصفية")
        self.filter.setAccessibleDescription("اكتب حروفاً لتصفية القائمة")
        layout.addWidget(self.filter)
        self.list = QListWidget(self)
        self.list.setAccessibleName(title)
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list.setTabKeyNavigation(False)
        layout.addWidget(self.list, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel, self)
        buttons.button(QDialogButtonBox.Ok).setText("موافق")
        buttons.button(QDialogButtonBox.Cancel).setText("إلغاء")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.setTabOrder(self.filter, self.list)
        self.setTabOrder(self.list, buttons)
        self.setTabOrder(buttons, self.filter)
        self.filter.textChanged.connect(self._apply)
        self.list.itemActivated.connect(lambda _item: self.accept())
        self._current_key = current_key
        self._apply()

    def _apply(self):
        needle = self.filter.text().strip().lower()
        self.list.clear()
        for key, text in self._rows:
            if needle and needle not in text.lower():
                continue
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole, key)
            self.list.addItem(item)
            if self._current_key is not None and key == self._current_key:
                self.list.setCurrentItem(item)
        if self.list.currentRow() < 0 and self.list.count():
            self.list.setCurrentRow(0)

    def selected_key(self):
        item = self.list.currentItem()
        return item.data(Qt.UserRole) if item else None


class ListDialog(QDialog):
    """قائمة قراءة: يتنقل فيها قارئ الشاشة بالأسهم عنصراً عنصراً."""

    def __init__(self, parent, title, header, items):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setLayoutDirection(Qt.RightToLeft)
        self.resize(620, 540)
        layout = QVBoxLayout(self)
        if header:
            label = QLabel(header, self)
            label.setWordWrap(True)
            label.setAccessibleName(header)
            layout.addWidget(label)
        self.list = QListWidget(self)
        self.list.setAccessibleName(title)
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list.setTabKeyNavigation(False)
        self.list.setAlternatingRowColors(True)
        for text in items:
            self.list.addItem(QListWidgetItem(text))
        if self.list.count():
            self.list.setCurrentRow(0)
        layout.addWidget(self.list, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Close, self)
        buttons.button(QDialogButtonBox.Close).setText("إغلاق")
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)
        self.setTabOrder(self.list, buttons)
        self.setTabOrder(buttons, self.list)


class TextViewDialog(QDialog):
    def __init__(self, parent, title, text, announce=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setLayoutDirection(Qt.RightToLeft)
        self.resize(640, 560)
        layout = QVBoxLayout(self)
        view = ReadOnlyTextView(self)
        view.setPlainText(text)
        view.setAccessibleName(title)
        layout.addWidget(view, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Close, self)
        buttons.button(QDialogButtonBox.Close).setText("إغلاق")
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)
        self.setTabOrder(view, buttons)
        self.setTabOrder(buttons, view)
        self.view = view


class DeviceVolumeRow(QWidget):
    """سطر واحد: جهاز ومزلقه. كل تغيير يُطبَّق فوراً ويُقرأ مرتجعه."""

    def __init__(self, parent, index, devices, backend, announce):
        super().__init__(parent)
        self.backend = backend
        self.announce = announce
        self.index = index
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)

        self.combo = QComboBox(self)
        for ident, name in devices:
            self.combo.addItem(name, ident)
        self.combo.setAccessibleName("جهاز السطر %d" % index)
        self.combo.setAccessibleDescription(
            "اختر جهاز الإخراج لهذا السطر بالأسهم، ثم انتقل بزر Tab إلى مزلق مستواه.")
        self.combo.setMinimumWidth(190)

        self.slider = QSlider(Qt.Horizontal, self)
        self.slider.setRange(0, 100)
        self.slider.setSingleStep(5)
        self.slider.setPageStep(10)
        self.slider.setTickInterval(25)
        self.slider.setTickPosition(QSlider.TicksBelow)
        self.slider.setMinimumWidth(170)
        self.slider.setAccessibleName("مستوى السطر %d" % index)

        self.value_label = QLabel("…", self)
        self.value_label.setMinimumWidth(56)

        row.addWidget(self.combo, 3)
        row.addWidget(self.slider, 3)
        row.addWidget(self.value_label, 1)

        self.combo.currentIndexChanged.connect(self._load_current)
        self.slider.valueChanged.connect(self._apply_current)
        self._load_current()

    def device_id(self):
        return self.combo.currentData()

    def _describe_slider(self, level):
        self.slider.setAccessibleDescription(
            "مستوى %s الآن %d بالمئة. الأسهم تغيّره فوراً."
            % (self.combo.currentText(), level))

    def _load_current(self, *_args):
        ident = self.device_id()
        if not ident:
            return
        level = self.backend.get_level(ident)
        if level is None:
            self.value_label.setText("؟")
            self.slider.setAccessibleDescription(
                "تعذر قراءة مستوى %s" % self.combo.currentText())
            return
        self.slider.blockSignals(True)
        self.slider.setValue(level)
        self.slider.blockSignals(False)
        self.value_label.setText("%d%%" % level)
        self._describe_slider(level)

    def _apply_current(self, value):
        ident = self.device_id()
        if not ident:
            return
        success, actual, reason = self.backend.set_level(ident, value)
        shown = actual if actual is not None else value
        self.value_label.setText("%d%%" % shown)
        if success:
            self._describe_slider(shown)
        else:
            self.announce("تعذر ضبط %s: %s" % (self.combo.currentText(), reason or "سبب غير معروف"))

    def level(self):
        return self.slider.value()


class DeviceVolumeDialog(QDialog):
    """نافذة مستوى الأجهزة: سطر لكل جهاز، بلا زر حفظ، وكل تغيير يُطبَّق فوراً."""

    MAX_ROWS = 8

    def __init__(self, parent, backend, saved_rows, announce):
        super().__init__(parent)
        self.backend = backend
        self.announce = announce
        self.rows = []
        self.setWindowTitle("مستوى الأجهزة")
        self.setMinimumWidth(720)

        outer = QVBoxLayout(self)
        intro = QLabel(
            "منزلق «صوت البرنامج» في النافذة الرئيسية يضبط صوت هذا البرنامج وحده. "
            "أما منزلقات هنا فتضبط مستوى كل جهاز إخراج في ويندوز، أي كل ما يُسمع من ذلك الجهاز. "
            "الصوت الذي تسمعه = صوت البرنامج × مستوى الجهاز، فرفع أحدهما لا يلغي الآخر.",
            self,
        )
        intro.setWordWrap(True)
        intro.setAccessibleName("شرح العلاقة بين صوت البرنامج ومستوى الأجهزة")
        outer.addWidget(intro)

        self.devices = backend.devices() if backend.available else []
        if not self.devices:
            note = QLabel(
                "لا أجهزة إخراج متاحة الآن: %s" % (backend.reason or "غير معروف"), self)
            note.setWordWrap(True)
            outer.addWidget(note)

        self.rows_box = QVBoxLayout()
        self.rows_box.setSpacing(10)
        outer.addLayout(self.rows_box)

        controls = QHBoxLayout()
        self.btn_add = QPushButton("إضافة سطر", self)
        self.btn_add.setAccessibleDescription("يضيف سطراً لجهاز إضافي، حتى ثمانية أسطر.")
        self.btn_add.clicked.connect(lambda: self.add_row())
        self.btn_remove = QPushButton("حذف آخر سطر", self)
        self.btn_remove.setAccessibleDescription("يحذف آخر سطر في النافذة.")
        self.btn_remove.clicked.connect(self.remove_row)
        self.btn_close = QPushButton("إغلاق", self)
        self.btn_close.setAccessibleDescription("يغلق النافذة. لا يوجد زر حفظ، فكل تغيير محفوظ فوراً.")
        self.btn_close.setDefault(True)
        self.btn_close.clicked.connect(self.accept)
        controls.addWidget(self.btn_add)
        controls.addWidget(self.btn_remove)
        controls.addStretch(1)
        controls.addWidget(self.btn_close)
        outer.addLayout(controls)

        if not self.devices:
            for button in (self.btn_add, self.btn_remove):
                button.setEnabled(False)
        else:
            entries = list(saved_rows or [])[: self.MAX_ROWS]
            for entry in entries:
                self.add_row(entry)
            while len(self.rows) < 2 and len(self.rows) < len(self.devices) + 1:
                if not self.add_row():
                    break
        self._wire_tab_order()

    def add_row(self, entry=None):
        if not self.devices or len(self.rows) >= self.MAX_ROWS:
            return False
        row = DeviceVolumeRow(
            self, len(self.rows) + 1, self.devices, self.backend, self.announce)
        if entry:
            index = row.combo.findData(entry.get("id"))
            if index >= 0:
                row.combo.setCurrentIndex(index)
        elif self.rows:
            # سطر جديد بلا اختيار محفوظ: ابدأ بجهاز مختلف عن السطر الأول إن أمكن
            row.combo.setCurrentIndex(len(self.rows) % len(self.devices))
        self.rows_box.addWidget(row)
        self.rows.append(row)
        self._wire_tab_order()
        return True

    def remove_row(self):
        if len(self.rows) <= 1:
            self.announce("لا يمكن حذف السطر الأخير")
            return
        row = self.rows.pop()
        self.rows_box.removeWidget(row)
        row.setParent(None)
        row.deleteLater()
        self._wire_tab_order()
        self.announce("حُذف السطر الأخير")

    def _wire_tab_order(self):
        chain = []
        for row in self.rows:
            chain.extend([row.combo, row.slider])
        chain.extend([self.btn_add, self.btn_remove, self.btn_close])
        for first, second in zip(chain, chain[1:]):
            self.setTabOrder(first, second)

    def levels(self):
        return [{"id": row.device_id(), "level": row.level()} for row in self.rows if row.device_id()]


class RadioWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.cfg = load_config()
        self.bridge = Bridge()
        self.speaker = Speaker()
        self.stations = []
        self.favorites = list(self.cfg.get("favorites") or [])
        self.now_playing_text = ""
        self.rate_kbps = 0
        self.buffer_seconds = 0
        self.last_status = "متوقف"
        self.loading = False
        self.recording_started = None
        self._last_status_push = 0.0
        self.volume = volume_mod.VolumeControl(log=lambda m: self._engine_log(m))
        self.device_volume = devicevolume_mod.DeviceVolume(log=lambda m: self._engine_log(m))
        self.volume.level = int(self.cfg.get("volume", 100) or 100)
        self._volume_warned = False
        self.history = dict(self.cfg.get("history") or {})
        self.station_played = []
        self.announce_titles = bool(self.cfg.get("announce_titles", True))
        self._last_title_announce = 0.0

        self.setWindowTitle(APP_NAME)
        self.setLayoutDirection(Qt.RightToLeft)
        self.resize(660, 460)

        central = QWidget(self)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)

        self.list = StationList(central)
        self.list.setAccessibleName("المحطات")
        self.list.setAccessibleDescription("اختر محطة بالأسهم ثم اضغط Enter للتشغيل. مفتاح القائمة يفتح كل الأوامر.")
        self.list.setAlternatingRowColors(True)
        self.list.setUniformItemSizes(True)
        layout.addWidget(self.list, 1)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.btn_toggle = QPushButton("تشغيل", central)
        self.btn_toggle.setAccessibleName("تشغيل المحطة المحددة")
        self.btn_toggle.setAccessibleDescription(
            "يشغّل المحطة المحددة في القائمة. نفس عمل مفتاح الإدخال.")
        self.btn_toggle.setMinimumHeight(34)
        self.btn_toggle.setMinimumWidth(96)
        self.btn_toggle.clicked.connect(self.toggle_playback)
        buttons.addWidget(self.btn_toggle)

        self.volume_label = QLabel("صوت البرنامج: 100%", central)
        self.volume_label.setAccessibleName("صوت البرنامج 100 بالمئة")
        buttons.addWidget(self.volume_label)

        self.volume_slider = QSlider(Qt.Horizontal, central)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setSingleStep(5)
        self.volume_slider.setPageStep(10)
        self.volume_slider.setTickInterval(25)
        self.volume_slider.setTickPosition(QSlider.TicksBelow)
        self.volume_slider.setMinimumWidth(170)
        self.volume_slider.setAccessibleName("صوت البرنامج")
        self.volume_slider.setAccessibleDescription(
            "صوت هذا البرنامج وحده. الأسهم ترفعه وتخفضه، وHome وEnd للأقصى والأدنى. "
            "مستوى الجهاز نفسه من زر مستوى الأجهزة المجاور.")
        self.volume_slider.valueChanged.connect(self._on_volume_changed)
        buttons.addWidget(self.volume_slider)

        self.btn_device_volume = QPushButton("مستوى الأجهزة…", central)
        self.btn_device_volume.setAccessibleName("مستوى الأجهزة")
        self.btn_device_volume.setAccessibleDescription(
            "يفتح نافذة فيها سطر لكل جهاز إخراج، بمربع اختيار ومزلق لمستوى ذلك الجهاز في ويندوز. "
            "منزلق البرنامج يضبط صوت البرنامج، وهذه تضبط مستوى الجهاز، والاثنان يتضاعفان.")
        self.btn_device_volume.setMinimumHeight(30)
        self.btn_device_volume.clicked.connect(self.open_device_volumes)
        buttons.addWidget(self.btn_device_volume)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        self.volume_slider.blockSignals(True)
        self.volume_slider.setValue(int(self.volume.level))
        self.volume_slider.blockSignals(False)
        self._refresh_volume_label(int(self.volume.level))

        self.status = ReadOnlyTextView(central)
        self.status.setAccessibleName("الحالة")
        self.status.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.status.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.status.setFixedHeight(self.fontMetrics().height() * 3 + 14)
        self.status.setPlainText("متوقف. اضغط مفتاح القائمة لعرض كل الأوامر.")
        layout.addWidget(self.status)

        self.setCentralWidget(central)
        self.setTabOrder(self.list, self.btn_toggle)
        self.setTabOrder(self.btn_toggle, self.volume_slider)
        self.setTabOrder(self.volume_slider, self.btn_device_volume)
        self.setTabOrder(self.btn_device_volume, self.status)
        self.setTabOrder(self.status, self.list)

        self.engine = radio_engine.RadioEngine(
            log=self._engine_log,
            on_status=lambda text: self.bridge.status.emit(text),
            on_now_playing=lambda text: self.bridge.now_playing.emit(text),
            on_stats=lambda kbps, buf: self.bridge.stats.emit(kbps, buf),
            on_audio_started=lambda: self.bridge.audio_started.emit(),
        )
        self.engine.prebuffer = int(self.cfg.get("prebuffer") or 8)
        self.engine.device_name = self.cfg.get("device") or ""

        self.bridge.status.connect(self._on_status)
        self.bridge.now_playing.connect(self._on_now_playing)
        self.bridge.stats.connect(self._on_stats)
        self.bridge.stations.connect(self._on_stations)
        self.bridge.countries.connect(self._show_country_dialog)
        self.bridge.devices.connect(self._show_device_dialog)
        self.bridge.played.connect(self._on_station_played)
        self.bridge.audio_started.connect(self._on_audio_started)
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.timeout.connect(lambda: save_config(self.cfg))
        self._update_toggle()
        self.bridge.announce.connect(self.speaker.speak)
        self.bridge.logline.connect(self._append_log)
        self.bridge.status.connect(lambda t: self._engine_log("حالة: %s" % t, emit=False))

        self.log_lines = []
        self._build_actions()
        self.list.playRequested.connect(self.play_selected)
        self.list.itemActivated.connect(lambda _item: self.play_selected())

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._refresh_status)
        self.timer.start(10000)

        self._load_stations(self.cfg.get("country") or "MA", self.cfg.get("view") or "country")
        log("بدأ التطبيق")

    # ---------------- سجل ----------------

    def _engine_log(self, message, emit=True):
        log(message)
        if emit:
            self.bridge.logline.emit(message)

    def _append_log(self, message):
        stamp = time.strftime("%H:%M:%S")
        self.log_lines.append("[%s] %s" % (stamp, message))
        if len(self.log_lines) > 800:
            del self.log_lines[:200]

    # ---------------- الأوامر ----------------

    def _action(self, text, slot, shortcut=None, tip=None):
        act = QAction(text, self)
        if shortcut:
            act.setShortcut(QKeySequence(shortcut))
        if tip:
            act.setStatusTip(tip)
            act.setToolTip(tip)
        act.triggered.connect(slot)
        return act

    def _build_actions(self):
        self.act_play = self._action("تشغيل المحطة المحددة", self.play_selected, None, "Enter")
        self.act_stop = self._action("إيقاف", self.stop_playback, "S")
        self.act_record = self._action("تسجيل / إيقاف التسجيل", self.toggle_record, "R")
        self.act_now = self._action("ما يُشغَّل الآن", self.announce_now_playing, "Ctrl+N")
        self.act_history = self._action("أغاني المحطة وما شُغّل", self.show_history, "Ctrl+H")
        self.act_announce = self._action("الإعلان عن الأغنية عند تغيّرها", self.toggle_announce, "Alt+A")
        self.act_announce.setCheckable(True)
        self.act_announce.setChecked(self.announce_titles)
        self.act_country = self._action("اختيار الدولة…", self.choose_country, "Ctrl+D")
        self.act_filter = self._action("تصفية المحطات في القائمة…", self.filter_stations, "Ctrl+F")
        self.act_fav_show = self._action("عرض المفضلة", self.show_favorites, "Ctrl+M")
        self.act_fav_toggle = self._action("إضافة المحطة للمفضلة أو إزالتها", self.toggle_favorite, "Ctrl+B")
        self.act_device = self._action("اختيار جهاز الإخراج…", self.choose_device, "Ctrl+O")
        self.act_buffer = self._action("مدة المخزن المؤقت قبل التشغيل…", self.choose_prebuffer, "Ctrl+T")
        self.act_info = self._action("معلومات المحطة…", self.show_info, "Ctrl+I")
        self.act_folder = self._action("فتح مجلد التسجيلات", self.open_recordings, "Ctrl+J")
        self.act_vol_up = self._action("رفع الصوت", lambda: self._nudge_volume(5), "Ctrl+Up")
        self.act_vol_down = self._action("خفض الصوت", lambda: self._nudge_volume(-5), "Ctrl+Down")
        self.act_vol_diag = self._action("تشخيص الصوت", self.volume_diagnostic, "Ctrl+Shift+V")
        self.act_device_volume = self._action(
            "مستوى الأجهزة", self.open_device_volumes, "Ctrl+Shift+D")
        self.act_reconnect = self._action("إعادة الاتصال بالمحطة", self.reconnect, "F5")
        self.act_log = self._action("عرض السجل", self.show_log, "Ctrl+L")
        self.act_help = self._action("مساعدة", self.show_help, "F1")
        self.act_reload = self._action("إعادة تحميل قائمة المحطات", self.reload_stations, "Ctrl+R")
        self.act_quit = self._action("خروج", self.close, "Ctrl+Q")

        groups = [
            [self.act_play, self.act_stop, self.act_record, self.act_now,
             self.act_history, self.act_announce],
            [self.act_country, self.act_reload, self.act_filter, self.act_fav_show, self.act_fav_toggle],
            [self.act_device, self.act_buffer, self.act_vol_up, self.act_vol_down,
             self.act_vol_diag, self.act_device_volume, self.act_info, self.act_folder],
            [self.act_reconnect, self.act_log, self.act_help, self.act_quit],
        ]
        flat = []
        for group in groups:
            if flat:
                flat.append(None)
            flat.extend(group)
        for act in flat:
            for target in (self, self.list, self.status):
                if act is None:
                    target.addAction(QAction(target))
                else:
                    target.addAction(act)
        self.setContextMenuPolicy(Qt.ActionsContextMenu)
        self.list.setContextMenuPolicy(Qt.ActionsContextMenu)
        self.status.setContextMenuPolicy(Qt.ActionsContextMenu)

        menubar = self.menuBar()
        menubar.setLayoutDirection(Qt.RightToLeft)
        menu = menubar.addMenu("الراديو")
        for group in groups:
            for act in group:
                menu.addAction(act)
            menu.addSeparator()
        self.list.setContextMenuPolicy(Qt.ActionsContextMenu)

    # ---------------- القوائم والمحطات ----------------

    def _load_stations(self, country_code, view="country"):
        if self.loading:
            return
        if view == "favorites":
            self.bridge.stations.emit("favorites", list(self.favorites), "")
            return
        self.loading = True
        self._set_status("جاري تحميل محطات الدولة…")
        self.bridge.announce.emit("جاري تحميل المحطات")

        def work():
            try:
                data = fetch_stations(country_code)
                self.bridge.stations.emit("country", data, "")
            except Exception as exc:
                self.bridge.stations.emit("country", [], str(exc))

        threading.Thread(target=work, daemon=True).start()

    def _on_stations(self, mode, data, error):
        self.loading = False
        self.stations = list(data or [])
        self.list.clear()
        if error:
            self._set_status("تعذر تحميل المحطات: %s" % error)
            self.bridge.announce.emit("تعذر تحميل المحطات")
            return
        for station in self.stations:
            self.list.addItem(self._item_for(station))
        if self.list.count():
            self.list.setCurrentRow(0)
            self._set_status("%d محطة. اختر بالأسهم ثم اضغط مفتاح الإدخال. كل الأوامر في قائمة السياق." % self.list.count())
        else:
            self._set_status("لا توجد محطات مدعومة لهذه الدولة. جرّب دولة أخرى من قائمة السياق.")
            self.bridge.announce.emit("لا توجد محطات مدعومة لهذه الدولة")
        self._engine_log("تم تحميل %d محطة (%s)" % (len(self.stations), mode))

    def _item_for(self, station):
        tech = []
        if station.get("bitrate"):
            tech.append("%dk" % station["bitrate"])
        if station.get("codec"):
            tech.append(station["codec"])
        label = station["name"]
        if tech:
            label = "%s (%s)" % (label, " ".join(tech))
        item = QListWidgetItem(label)
        item.setData(Qt.UserRole, station)
        item.setToolTip(station.get("url_resolved") or "")
        return item

    def reload_stations(self):
        self._load_stations(self.cfg.get("country") or "MA", self.cfg.get("view") or "country")

    def current_station(self):
        item = self.list.currentItem()
        return item.data(Qt.UserRole) if item else None

    # ---------------- التشغيل ----------------

    def play_selected(self):
        station = self.current_station()
        if not station:
            self.bridge.announce.emit("لا توجد محطة محددة")
            return
        t0 = time.perf_counter()
        self.engine.play(station)
        self._set_toggle("starting")
        self.cfg["last_station"] = station
        self._save_timer.start(800)
        self._set_status("جارٍ التشغيل: %s…" % station["name"])
        self.bridge.announce.emit("جارٍ التشغيل: %s" % station["name"])
        self.setWindowTitle("%s — %s" % (APP_NAME, station["name"]))
        self._load_station_played(station)
        self._engine_log(
            "الزر: تغيّرت حالته بعد %.0f مللي من الضغط" % ((time.perf_counter() - t0) * 1000)
        )

    def stop_playback(self):
        t0 = time.perf_counter()
        self.engine.stop()
        self._set_toggle("idle")
        self.setWindowTitle(APP_NAME)
        self.bridge.announce.emit("تم الإيقاف")
        self._engine_log(
            "زر الإيقاف: عاد بعد %.0f مللي" % ((time.perf_counter() - t0) * 1000)
        )

    def toggle_playback(self):
        if self.engine.playing():
            self.stop_playback()
        else:
            self.play_selected()

    def _set_toggle(self, state):
        """ثلاث حالات: خامل، جارٍ التشغيل، يعمل. الحالة تتغيّر في نفس الضغطة،
        فلا يبقى الزر ثابتاً على «تشغيل» ثوانٍ بينما البث يُخزَّن ويفتح جهاز الصوت."""
        if getattr(self, "_toggle_state", None) == state:
            return
        self._toggle_state = state
        if state == "starting":
            self.btn_toggle.setText("جارٍ التشغيل…")
            self.btn_toggle.setAccessibleName("جارٍ التشغيل، اضغط للإيقاف")
            self.btn_toggle.setAccessibleDescription(
                "بدأ تحميل المحطة وجهاز الصوت. الضغط يوقف المحاولة. نفس عمل حرف S.")
        elif state == "playing":
            self.btn_toggle.setText("إيقاف")
            self.btn_toggle.setAccessibleName("إيقاف الإذاعة")
            self.btn_toggle.setAccessibleDescription("يوقف التشغيل. نفس عمل حرف S.")
        else:
            self.btn_toggle.setText("تشغيل")
            self.btn_toggle.setAccessibleName("تشغيل المحطة المحددة")
            self.btn_toggle.setAccessibleDescription(
                "يشغّل المحطة المحددة في القائمة. نفس عمل مفتاح الإدخال.")

    def _update_toggle(self):
        if not self.engine.playing():
            self._set_toggle("idle")
        elif getattr(self, "_toggle_state", None) not in ("starting", "playing"):
            self._set_toggle("starting")

    def _refresh_volume_label(self, value):
        self.volume_label.setText("صوت البرنامج: %d%%" % value)
        self.volume_label.setAccessibleName("صوت البرنامج %d بالمئة" % value)

    def _on_volume_changed(self, value):
        self._refresh_volume_label(value)
        self.cfg["volume"] = int(value)
        if self.volume.set(value):
            self._save_timer.start(800)
        elif not self._volume_warned:
            self._volume_warned = True
            self.bridge.announce.emit("تحكم الصوت غير متاح الآن، وسأحاول عند التشغيل")
            self._engine_log("تحكم الصوت غير متاح: %s" % (self.volume.reason or "غير معروف"))

    def open_device_volumes(self):
        if not self.device_volume.available:
            message = "مستوى الأجهزة غير متاح: %s" % (self.device_volume.reason or "غير معروف")
            self._engine_log(message)
            self.bridge.announce.emit(message)
            return
        dialog = DeviceVolumeDialog(
            self,
            self.device_volume,
            self.cfg.get("device_levels") or [],
            self.bridge.announce.emit,
        )
        dialog.exec_()
        self.cfg["device_levels"] = dialog.levels()
        self._save_timer.start(400)

    def volume_diagnostic(self):
        report = self.volume.describe()
        self._engine_log("تشخيص الصوت: %s" % report)
        self._set_status(report)
        self.bridge.announce.emit(report)

    def _nudge_volume(self, delta):
        value = max(0, min(100, self.volume_slider.value() + delta))
        self.volume_slider.setValue(value)
        self.bridge.announce.emit("الصوت %d بالمئة" % value)

    def _on_audio_started(self):
        self._set_toggle("playing")
        self._apply_volume_soon(0)

    def _apply_volume_soon(self, attempt):
        """جلسة الصوت في ويندوز قد تتأخر لحظة عن بدء الجهاز، فنجرّب ثلاث مرات."""
        if self.volume.apply():
            self._volume_warned = False
            return
        if attempt < 3:
            QTimer.singleShot(
                400 + 600 * attempt, lambda: self._apply_volume_soon(attempt + 1)
            )
        elif not self._volume_warned:
            self._volume_warned = True
            self.bridge.announce.emit(
                "تحكم الصوت غير متاح: %s" % (self.volume.reason or "غير معروف"))

    def reconnect(self):
        station = self.engine.station or self.current_station()
        if not station:
            self.bridge.announce.emit("لا توجد محطة")
            return
        self.engine.play(station)
        self.bridge.announce.emit("إعادة الاتصال")

    # ---------------- التسجيل ----------------

    def toggle_record(self):
        if self.engine.recording():
            path = self.engine.stop_recording()
            self.bridge.announce.emit("تم إيقاف التسجيل")
            self._set_status("تم حفظ التسجيل: %s" % (path or ""))
            self._engine_log("أُوقف التسجيل: %s" % path)
            return
        if not self.engine.playing():
            self.bridge.announce.emit("شغّل محطة أولاً")
            self._set_status("لا يمكن التسجيل قبل تشغيل محطة")
            return
        station = self.engine.station or {}
        name = re.sub(r'[\\/:*?"<>|]+', " ", station.get("name") or "station").strip()
        codec = (station.get("codec") or "mp3").lower()
        ext = "ogg" if codec in ("ogg", "vorbis") else "mp3"
        stamp = time.strftime("%Y-%m-%d_%H-%M-%S")
        path = os.path.join(recordings_dir(), "%s_%s.%s" % (name[:60], stamp, ext))
        if self.engine.start_recording(path):
            self.bridge.announce.emit("بدأ التسجيل")
            self._set_status("جاري التسجيل: %s" % os.path.basename(path))
        else:
            self.bridge.announce.emit("تعذر بدء التسجيل")
            self._set_status("تعذر إنشاء ملف التسجيل")

    def open_recordings(self):
        path = recordings_dir()
        try:
            os.startfile(path)  # type: ignore[attr-defined]
        except Exception as exc:
            self._engine_log("تعذر فتح المجلد: %s" % exc)
            self._set_status("مجلد التسجيلات: %s" % path)

    # ---------------- الاختيارات ----------------

    def choose_country(self):
        self._set_status("جاري تحميل قائمة الدول…")

        def work():
            try:
                self.bridge.countries.emit(fetch_countries(), "")
            except Exception as exc:
                self.bridge.countries.emit([], str(exc))

        threading.Thread(target=work, daemon=True).start()

    def _show_country_dialog(self, countries, error):
        if error or not countries:
            self._set_status("تعذر تحميل الدول: %s" % (error or "قائمة فارغة"))
            self.bridge.announce.emit("تعذر تحميل قائمة الدول")
            return
        rows = [("%s|%s" % (c["code"], c["name"]),
                 "%s — %d محطة" % (c["arabic"], c["count"])) for c in countries]
        current = self.cfg.get("country") or "MA"
        current_key = None
        for key, _text in rows:
            if key.split("|")[0] == current:
                current_key = key
                break
        dialog = PickDialog(self, "اختيار الدولة", "اكتب اسم الدولة أو رمزها ثم Enter", rows, current_key)
        if dialog.exec_() == QDialog.Accepted:
            key = dialog.selected_key()
            if not key:
                return
            code = key.split("|")[0]
            self.cfg["country"] = code
            self.cfg["view"] = "country"
            save_config(self.cfg)
            self._load_stations(code, "country")

    def choose_device(self):
        self._set_status("جاري قراءة أجهزة الإخراج…")

        def work():
            try:
                self.bridge.devices.emit(self.engine.devices(), "")
            except Exception as exc:
                self.bridge.devices.emit([], str(exc))

        threading.Thread(target=work, daemon=True).start()

    def _show_device_dialog(self, names, error):
        if error:
            self._set_status("تعذر قراءة أجهزة الإخراج: %s" % error)
            self.bridge.announce.emit("تعذر قراءة أجهزة الإخراج")
            return
        rows = [("", "الجهاز الافتراضي في النظام")] + [(n, n) for n in names]
        dialog = PickDialog(self, "جهاز الإخراج", "اختر جهاز الإخراج ثم Enter", rows, self.engine.device_name or "")
        if dialog.exec_() == QDialog.Accepted:
            name = dialog.selected_key()
            if name is None:
                return
            self.engine.device_name = name or ""
            self.cfg["device"] = self.engine.device_name
            save_config(self.cfg)
            label = name or "الجهاز الافتراضي"
            self.bridge.announce.emit("جهاز الإخراج: %s" % label)
            self._set_status("جهاز الإخراج: %s" % label)
            if self.engine.playing():
                self.reconnect()

    def choose_prebuffer(self):
        value, ok = QInputDialog.getInt(
            self, "المخزن المؤقت",
            "ثواني التخزين قبل التشغيل (من 3 إلى 30).\nكلما زادت قلّ التقطيع وزاد تأخر البدء:",
            int(self.engine.prebuffer), 3, 30, 1,
        )
        if ok:
            self.engine.prebuffer = int(value)
            self.cfg["prebuffer"] = int(value)
            save_config(self.cfg)
            self._set_status("المخزن المؤقت: %d ثانية" % value)
            self.bridge.announce.emit("المخزن المؤقت %d ثانية" % value)

    def filter_stations(self):
        text, ok = QInputDialog.getText(self, "تصفية", "اكتب جزءاً من اسم المحطة (اتركه فارغاً للكل):")
        if not ok:
            return
        needle = (text or "").strip().lower()
        self.list.clear()
        shown = 0
        for station in self.stations:
            haystack = " ".join([station["name"], station.get("tags", ""), station.get("language", "")]).lower()
            if needle and needle not in haystack:
                continue
            self.list.addItem(self._item_for(station))
            shown += 1
        if shown:
            self.list.setCurrentRow(0)
        self._set_status("%d محطة بعد التصفية" % shown)

    def show_favorites(self):
        self.cfg["view"] = "favorites"
        save_config(self.cfg)
        self.bridge.stations.emit("favorites", list(self.favorites), "")

    def toggle_favorite(self):
        station = self.current_station()
        if not station:
            return
        uid = station.get("stationuuid") or station.get("url_resolved")
        for index, fav in enumerate(self.favorites):
            if (fav.get("stationuuid") or fav.get("url_resolved")) == uid:
                del self.favorites[index]
                self.cfg["favorites"] = self.favorites
                save_config(self.cfg)
                self.bridge.announce.emit("أُزيلت من المفضلة")
                self._set_status("أُزيلت %s من المفضلة" % station["name"])
                return
        self.favorites.append(station)
        self.cfg["favorites"] = self.favorites
        save_config(self.cfg)
        self.bridge.announce.emit("أُضيفت إلى المفضلة")
        self._set_status("أُضيفت %s إلى المفضلة" % station["name"])

    # ---------------- المعلومات ----------------

    def show_info(self):
        station = self.engine.station or self.current_station()
        if not station:
            self.bridge.announce.emit("لا توجد محطة")
            return
        code = station.get("countrycode") or ""
        country = countries_ar.AR.get(code, station.get("country") or "")
        lines = [
            "الاسم: %s" % station.get("name", ""),
            "الدولة: %s" % (country or "غير معروفة"),
            "الترميز: %s" % (station.get("codec") or "غير معروف"),
            "سرعة البث: %s كيلوبت/ث" % (station.get("bitrate") or "غير معروفة"),
            "اللغة: %s" % (station.get("language") or "غير معروفة"),
            "الوسوم: %s" % (station.get("tags") or "لا يوجد"),
            "الموقع: %s" % (station.get("homepage") or "لا يوجد"),
            "التقييم: %s" % station.get("votes", 0),
            "الرابط: %s" % station.get("url_resolved", ""),
            "",
            "ما يُشغَّل الآن: %s" % (self.now_playing_text or "المحطة لا ترسل عنوان المقطع"),
            "حالة التشغيل: %s" % ("يعمل" if self.engine.playing() else "متوقف"),
            "التسجيل: %s" % ("جاري" if self.engine.recording() else "متوقف"),
            "جهاز الإخراج: %s" % (self.engine.device_name or "الافتراضي"),
            "المخزن المؤقت: %d ثانية" % self.engine.prebuffer,
            "مرات إعادة الاتصال: %d" % self.engine.reconnects,
            "مرات إعادة بناء الصوت: %d" % self.engine.rebuilds,
            "استهلاك الشبكة الآن: %d كيلوبت/ث" % self.rate_kbps,
            "المخزن الحالي: %d ثانية" % self.buffer_seconds,
        ]
        TextViewDialog(self, "معلومات المحطة", "\n".join(lines)).exec_()

    def announce_now_playing(self):
        text = self.now_playing_text or "المحطة لا ترسل عنوان المقطع"
        self.bridge.announce.emit(text)
        self._set_status(text)

    @staticmethod
    def _station_key(station):
        return (station or {}).get("stationuuid") or (station or {}).get("url_resolved") or ""

    def _load_station_played(self, station):
        self.station_played = []
        key = self._station_key(station)

        def work():
            try:
                titles = fetch_station_played(station)
            except Exception:
                titles = []
            if titles:
                self.bridge.played.emit((key, titles))

        threading.Thread(target=work, daemon=True).start()

    def _on_station_played(self, payload):
        key, titles = payload
        if key != self._station_key(self.engine.station or {}):
            return
        self.station_played = list(titles or [])
        self._engine_log("قائمة المحطة المنشورة: %d عنواناً" % len(self.station_played))

    def toggle_announce(self, checked):
        self.announce_titles = bool(checked)
        self.cfg["announce_titles"] = self.announce_titles
        save_config(self.cfg)
        self.bridge.announce.emit("الإعلان عن الأغنية: %s" % ("مفعّل" if self.announce_titles else "متوقف"))
        self._set_status("الإعلان عن الأغنية عند تغيّرها: %s"
                         % ("مفعّل" if self.announce_titles else "متوقف"))

    def show_history(self):
        station = self.engine.station or self.current_station()
        if not station:
            self.bridge.announce.emit("لا توجد محطة محددة")
            return
        key = self._station_key(station)
        observed = list(self.history.get(key) or [])
        items = []
        if self.now_playing_text:
            items.append("الآن: %s" % self.now_playing_text)
        for title in self.station_played[:40]:
            items.append("من المحطة: %s" % title)
        for stamp, title in reversed(observed[-300:]):
            items.append("%s  %s" % (stamp[11:19], title))
        if not items:
            items = ["لا يوجد سجل بعد. يبدأ السجل تلقائياً أثناء الاستماع."]
        header = "سجل الأغاني — %s" % (station.get("name") or "")
        ListDialog(self, "أغاني المحطة وما شُغّل", header, items).exec_()

    def show_log(self):
        text = "\n".join(self.log_lines) or "السجل فارغ"
        TextViewDialog(self, "السجل", text).exec_()

    def show_help(self):
        text = (
            "كيف تستخدم راديو التنين\n\n"
            "1. أول ما يفتح البرنامج، اختر الدولة من قائمة السياق: اضغط مفتاح القائمة أو Shift+F10، "
            "ثم اختر «اختيار الدولة»، اكتب اسم الدولة ثم Enter.\n"
            "2. تحرّك في قائمة المحطات بالأسهم، واضغط Enter لتشغيل المحطة التي تريدها.\n"
            "3. لإيقاف الإذاعة اضغط حرف S.\n"
            "4. للتسجيل اضغط حرف R، ولإيقاف التسجيل اضغط R مرة أخرى. "
            "الملف يُحفظ في مجلد التسجيلات، وتفتحه من قائمة السياق.\n"
            "5. لتغيير جهاز الإخراج: قائمة السياق ثم «اختيار جهاز الإخراج».\n"
            "6. لمعرفة ما يُشغَّل الآن: Ctrl+N. ولمعرفة الأغاني التي مرّت على المحطة: Ctrl+H، "
            "تتنقل فيها بالأسهم.\n"
            "7. البرنامج يعلن اسم الأغنية عند تغيّرها بصوت NVDA. لإيقاف هذا الإعلان أو تشغيله: Alt+A.\n"
            "8. إذا تقطّع الصوت: زد مدة المخزن المؤقت من قائمة السياق، أو اضغط F5 لإعادة الاتصال.\n"
            "9. الصوت: بعد الزر منزلق «مستوى الصوت». انتقل إليه بزر Tab ثم ارفعه أو اخفضه بالأسهم، وHome وEnd للأقصى والأدنى. ومن أي مكان: Ctrl+Up وCtrl+Down.\n"
            "10. كل الأوامر موجودة في قائمة السياق، ومفتاحها معروض بجانب اسمها.\n"
            "11. للتنقل بين القائمة وسطر الحالة استخدم Tab، لكنك لا تحتاج ذلك: كل الأوامر في قائمة السياق.\n"
        )
        TextViewDialog(self, "مساعدة", text).exec_()

    # ---------------- الحالة ----------------

    def _write_status(self, text):
        if self.status.toPlainText() != text:
            self.status.setPlainText(text)

    def _set_status(self, text):
        self.last_status = text
        self._write_status(text)

    def _on_status(self, text):
        self.last_status = text
        if text == "متوقف":
            self._set_toggle("idle")
        important = (text.startswith("يعمل:") or text.startswith("تعذر")
                     or "انقطع" in text or "عاد الاتصال" in text
                     or "إعادة بناء" in text)
        now = time.time()
        if important or now - self._last_status_push >= 1.0:
            self._last_status_push = now
            self._refresh_status()
        if important:
            self.bridge.announce.emit(text)

    def _on_now_playing(self, text):
        self.now_playing_text = text
        self._refresh_status()
        if not text:
            return
        key = self._station_key(self.engine.station or {})
        if key:
            entries = self.history.setdefault(key, [])
            if not entries or entries[-1][1] != text:
                entries.append([time.strftime("%Y-%m-%d %H:%M:%S"), text])
                del entries[:-300]
                if len(self.history) > 40:
                    for old in list(self.history)[:-40]:
                        self.history.pop(old, None)
                self.cfg["history"] = self.history
                save_config(self.cfg)
        if self.announce_titles and time.time() - self._last_title_announce > 20:
            self._last_title_announce = time.time()
            self.bridge.announce.emit("الآن: %s" % text)

    def _on_stats(self, kbps, buffer_seconds):
        self.rate_kbps = kbps
        self.buffer_seconds = buffer_seconds

    def _refresh_status(self, force=True):
        lines = []
        if self.engine.playing():
            station = self.engine.station or {}
            lines.append("يعمل: %s" % (station.get("name") or ""))
            if self.now_playing_text:
                lines.append("الآن: %s" % self.now_playing_text)
            extra = []
            if self.rate_kbps:
                extra.append("الشبكة: %d كيلوبت/ث" % self.rate_kbps)
            if self.buffer_seconds:
                extra.append("المخزن: %d ث" % self.buffer_seconds)
            if self.engine.recording():
                extra.append("تسجيل جارٍ")
            if self.engine.reconnects:
                extra.append("إعادة اتصال: %d" % self.engine.reconnects)
            if extra:
                lines.append(" · ".join(extra))
        else:
            lines.append(self.last_status or "متوقف")
        self._write_status("\n".join(line for line in lines if line))
        self._update_toggle()

    def closeEvent(self, event):
        try:
            self.engine.stop()
        except Exception:
            pass
        self.cfg["view"] = self.cfg.get("view") or "country"
        save_config(self.cfg)
        super().closeEvent(event)


def main():
    setup_logging()
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setLayoutDirection(Qt.RightToLeft)
    font = QFont("Segoe UI", 11)
    app.setFont(font)

    def hook(exc_type, exc_value, exc_tb):
        import traceback
        text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        log("خطأ غير متوقع: %s" % text)
        try:
            QMessageBox.critical(None, "خطأ", "حدث خطأ:\n%s" % exc_value)
        except Exception:
            pass

    sys.excepthook = hook
    window = RadioWindow()
    window.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
