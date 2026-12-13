#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""راديو التنين — مشغل إذاعات إنترنت صغير لـ Windows، مصمم لقارئ الشاشة NVDA.

الواجهة الرئيسية: قائمة المحطات وسطر حالة فقط.
كل شيء آخر في قائمة السياق (مفتاح القائمة أو Shift+F10) وفي شريط القوائم.
"""

import json
import logging
import logging.handlers
import os
import re
import sys
import threading
import time
import traceback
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
    QStyle,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

import countries_ar
import devicevolume as devicevolume_mod
import radio_engine
import volume as volume_mod

APP_NAME = "راديو التنين"
APP_ID = "RadioDragon"
APP_VERSION = "1.0"
USER_AGENT = "RadioDragon/1.0"
# لقطة المحطات في المستودع: خط المستخدم يصل إلى GitHub ولا يصل إلى مضيفات
# الدليل، فتُقرأ اللقطة أولاً ويبقى الدليل بديلاً لاحقاً.
SNAPSHOT_BASE = "https://raw.githubusercontent.com/hichamraqi/radio-dragon/main/stations"
SNAPSHOT_TIMEOUT = 8

MIRRORS = [
    # at1 وnl1 كانا في القائمة ولم يعودا موجودين في DNS أصلاً، فكان كل
    # تحميل يدفع ثمنهما بلا فائدة. هذه الأربعة تُجيب اليوم.
    "https://de1.api.radio-browser.info",
    "https://de2.api.radio-browser.info",
    "https://all.api.radio-browser.info",
    "https://fi1.api.radio-browser.info",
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
LOG_PATH = os.path.join(CONFIG_DIR, "app.log")
LOG_MAX_BYTES = 512 * 1024
LOG_BACKUPS = 3
COUNTRIES_CACHE = os.path.join(CONFIG_DIR, "countries.json")


def stations_cache_path(country_code):
    return os.path.join(CONFIG_DIR, "stations-%s.json" % (country_code or "MA").upper())


def load_cached_stations(country_code):
    """آخر قائمة جيدة محفوظة على القرص، تُعرض فوراً قبل أي شبكة."""
    try:
        with open(stations_cache_path(country_code), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict) and item.get("name")]
    except Exception:
        pass
    return []


def save_cached_stations(country_code, stations):
    try:
        with open(stations_cache_path(country_code), "w", encoding="utf-8") as fh:
            json.dump(stations, fh, ensure_ascii=False)
    except Exception as exc:
        log("تعذر حفظ قائمة المحطات: %s" % exc)


def recordings_dir():
    base = os.path.join(os.path.expanduser("~"), "Music", APP_ID)
    try:
        os.makedirs(base, exist_ok=True)
    except Exception:
        pass
    return base


def setup_logging():
    """سجل واحد يُضاف إليه، بحدّ حجم ودوران، فلا ينمو بلا نهاية.

    المستخدم طلب مرتين أن يكون للبرنامج ملف سجل يقرأه بنفسه، فكل ما يقوله
    البرنامج في سطر الحالة يُكتب هنا أيضاً.
    """
    try:
        handler = logging.handlers.RotatingFileHandler(
            LOG_PATH,
            maxBytes=LOG_MAX_BYTES,
            backupCount=LOG_BACKUPS,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter("%(asctime)s  %(levelname)s  %(message)s"))
        root = logging.getLogger()
        root.setLevel(logging.INFO)
        for old_handler in list(root.handlers):
            root.removeHandler(old_handler)
        root.addHandler(handler)
    except Exception:
        pass


def log(message):
    logging.info(message)


def load_config():
    defaults = {
        "country": "MA",
        "device": "",
        "prebuffer": 20,
        "quality": 32,
        "prebuffer_ceiling": 30,
        "favorites": [],
        "last_station": None,
        "view": "country",
    }
    fresh = not os.path.exists(CONFIG_PATH)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            defaults.update(data)
            fresh = False
    except Exception:
        pass
    if fresh:
        defaults["first_run"] = True
    return defaults


def save_config(cfg):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, ensure_ascii=False, indent=2)
    except Exception as exc:
        log("تعذر حفظ الإعدادات: %s" % exc)


# دليل المحطات: مهلة ثماني ثوانٍ ومحاولة واحدة لكل مرآة.
# المحاولات المتعددة على مرآة متعثرة كانت تضاعف الانتظار بلا فائدة، والقائمة
# المحفوظة تُعرض فوراً قبل الطلب، فالتأخير لا يُرى.
API_TIMEOUT = 6
# كم ثانية ننتظر جهاز التشغيل قبل أن نقول إن الصوت لم يُضبط.
VOLUME_WAIT_SECONDS = 20
API_ATTEMPTS = 1


def emit_bridge_safely(bridge, signal_name, *args):
    """إشارة من خيط المحرك بعد إغلاق النافذة: تُهمَل بدل إسقاط الخيط."""
    try:
        getattr(bridge, signal_name).emit(*args)
    except RuntimeError:
        pass


def emit_safely(window, signal_name, *args):
    """إرسال من خيط خلفي قد يبقى حياً بعد إغلاق النافذة.

    بعد الإغلاق يُحذف جسم Qt، فأي emit يرفع RuntimeError داخل خيط لا يقرأه أحد،
    ويكتب أثراً في المخرجات. هذا يُسكته بلا أن يخفي شيئاً آخر.
    """
    try:
        getattr(window.bridge, signal_name).emit(*args)
    except Exception:
        pass


def api_get(path, params=None, timeout=API_TIMEOUT, attempts=API_ATTEMPTS):
    """طلب من دليل المحطات: كل المرايا تُسأل معاً، وأول نجاح يفوز.

    كان الطلب يمرّ على المرايا واحدة بعد أخرى، فمرآة ميتة تستهلك المهلة
    كاملة قبل أن تُسأل الحيّة. الآن السقف الزمني هو مهلة واحدة.
    """
    query = ("?" + urllib.parse.urlencode(params)) if params else ""
    results = []
    errors = []
    lock = threading.Lock()
    winner = threading.Event()

    def ask(base):
        if winner.is_set():
            return
        try:
            req = urllib.request.Request(
                base + path + query, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
        except Exception as exc:
            with lock:
                errors.append("%s: %s" % (base.split("//")[-1], str(exc)[:80]))
            return
        with lock:
            if not results:
                results.append(data)
        winner.set()

    threads = [threading.Thread(target=ask, args=(base,), daemon=True) for base in MIRRORS]
    for thread in threads:
        thread.start()
    deadline = time.time() + timeout + 1.0
    for thread in threads:
        thread.join(max(0.0, deadline - time.time()))
    if results:
        return results[0]
    raise IOError("; ".join(errors) if errors else "بلا استجابة من دليل المحطات")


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
    try:
        out = fetch_snapshot_countries()
        if out:
            try:
                with open(COUNTRIES_CACHE, "w", encoding="utf-8") as fh:
                    json.dump(out, fh, ensure_ascii=False)
            except Exception:
                pass
            return out
    except Exception as exc:
        log("فهرس لقطة الدول غير متاح (%s)، أسأل الدليل" % exc)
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


def snapshot_url(country_code):
    return "%s/%s.json" % (SNAPSHOT_BASE, (country_code or "MA").upper())


def fetch_snapshot_json(name, timeout=SNAPSHOT_TIMEOUT):
    req = urllib.request.Request("%s/%s" % (SNAPSHOT_BASE, name),
                                 headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def fetch_snapshot_stations(country_code):
    """محطات الدولة من لقطة المستودع، بنفس شكل محطات الدليل."""
    data = fetch_snapshot_json("%s.json" % (country_code or "MA").upper())
    if not isinstance(data, list):
        raise IOError("لقطة غير صالحة")
    return [normalize_station(item) for item in data if isinstance(item, dict)]


def fetch_snapshot_countries():
    data = fetch_snapshot_json("index.json")
    countries = data.get("countries") if isinstance(data, dict) else None
    if not countries:
        raise IOError("فهرس اللقطة فارغ")
    out = []
    for code, info in countries.items():
        out.append({
            "code": code,
            "name": (info or {}).get("name") or code,
            "arabic": countries_ar.AR.get(code, (info or {}).get("name") or code),
            "count": int((info or {}).get("count") or 0),
        })
    out.sort(key=lambda c: c["arabic"])
    return out


def fetch_stations(country_code):
    source = "الدليل"
    try:
        snapshot = fetch_snapshot_stations(country_code)
    except Exception as exc:
        log("لقطة المحطات غير متاحة (%s)، أسأل الدليل مباشرة" % exc)
        snapshot = []
    if snapshot:
        source = "لقطة المستودع"
        raw = snapshot
    else:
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
    if good:
        log("محطات %s: %d من %s" % (country_code, len(good), source))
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


class VolumeSetter(threading.Thread):
    """يضبط مستوى الصوت على خيط مستقل، ويحتفظ بآخر قيمة فقط.

    COM على خيط الواجهة مع كل حركة منزلق هو سبب ثقل المنزلق: كل ضبط يعدّد
    الأجهزة والجلسات. هنا يُنشأ التحكم على هذا الخيط (فتُهيّأ COM عليه)،
    والقيم الوسيطة تُستبدل، فلا يُنفَّذ من سحب واحد إلا آخر قيمة.
    """

    def __init__(self, bridge, log):
        super().__init__(daemon=True)
        self.bridge = bridge
        self.log = log
        self.control = None
        self._lock = threading.Lock()
        self._pending = None
        self._wake = threading.Event()
        self._halt = False
        self._opened = ("", "")

    def post(self, level):
        with self._lock:
            self._pending = int(level)
        self._wake.set()

    def set_opened_device(self, name, device_id=""):
        """الجهاز الذي فتحه المحرّك فعلاً، يُقرأ على خيط الضبط قبل كل ضبط.

        التحكم بالصوت يعيش على خيط الضبط لا على خيط الواجهة، فإبلاغ الواجهة
        وحدها لم يكن يصل إليه، فبقي يرفض كل ضبط.
        """
        with self._lock:
            self._opened = ((name or "").strip(), str(device_id or "").strip())

    def stop(self):
        self._halt = True
        self._wake.set()

    def _emit(self, name, *args):
        """إشارة من خيط الضبط قد تصل بعد إغلاق النافذة: جسم Qt يكون محذوفاً.

        قراءة الإشارة نفسها (`self.bridge.volume_ready`) ترمي RuntimeError بعد
        حذف الجسر، فالحماية كانت لا تعمل لأنها تُنفَّذ بعد القراءة. هنا تُقرأ
        داخل الحماية، وإن فشلت يتوقف الخيط بدل أن يتكرر كل نصف ثانية.
        """
        try:
            signal = getattr(self.bridge, name)
        except RuntimeError:
            self._halt = True
            return
        try:
            signal.emit(*args)
        except RuntimeError:
            self._halt = True

    def run(self):
        try:
            self.control = volume_mod.VolumeControl(log=self.log)
        except Exception as exc:
            self.log("تعذر إنشاء التحكم بالصوت على خيط الضبط: %s" % exc)
            self._emit("volume_ready", False, "",
                       "تعذر إنشاء التحكم بالصوت: %s" % exc)
            return
        self._emit(
            "volume_ready",
            bool(getattr(self.control, "import_ok", False)),
            getattr(self.control, "pycaw_version", "") or "",
            getattr(self.control, "reason", "") or "",
        )
        while not self._halt:
            self._wake.wait(0.5)
            self._wake.clear()
            if self._halt:
                break
            with self._lock:
                level = self._pending
                self._pending = None
            if level is None:
                continue
            self.control.verify_again = False
            with self._lock:
                opened_name, opened_id = self._opened
            if opened_name or opened_id:
                self.control.set_opened_device(opened_name, opened_id)
            ok = self.control.set(level)
            self._emit(
                "volume_result",
                bool(ok),
                int(self.control.session_level if self.control.session_level is not None else -1),
                getattr(self.control, "reason", "") or "",
            )


class Bridge(QObject):
    status = pyqtSignal(str)
    now_playing = pyqtSignal(str)
    stats = pyqtSignal(int, int, int, str)
    stations = pyqtSignal(str, object, str)
    countries = pyqtSignal(object, str)
    devices = pyqtSignal(object, str)
    played = pyqtSignal(object)
    audio_started = pyqtSignal()
    announce = pyqtSignal(str)
    logline = pyqtSignal(str)
    volume_ready = pyqtSignal(bool, str, str)
    volume_result = pyqtSignal(bool, int, str)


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


# تنبيه لمن يعدّل هذا الملف: لا تُعِد الوراثة المختلطة مع أصناف Qt.
# class PickDialog(TabChain, QDialog) أسقطت العملية على ويندوز بخطأ
# "Windows fatal exception: access violation" عند إنشاء الصنف نفسه: لا نافذة،
# ولا سجل، ولا أثر. الطريقة الصحيحة: دالة عادية (tab_step) يستدعيها كل صنف
# من focusNextPrevChild، والوراثة تبقى من صنف Qt وحده.
def tab_step(widget, forward):
    """ينقل التركيز خطوة واحدة داخل سلسلة صريحة.

    كانت هذه طريقةً في صنف مختلط يُورَّث مع أصناف Qt (class X(TabChain, QDialog))،
    وذلك يُنتج تحذيرات Python تسمّي سطر الصنف نفسه في الطرفية، وهو ما يراه
    المستخدم ويظنّه عطلاً. الآن هي دالة عادية، ولا وراثة مختلطة في البرنامج.
    """
    chain = [item for item in widget.focus_chain()
             if item is not None and item.isVisible() and item.isEnabled()]
    if not chain:
        return False
    current = QApplication.focusWidget()
    if current in chain:
        index = chain.index(current)
        target = chain[(index + (1 if forward else -1)) % len(chain)]
    else:
        target = chain[0] if forward else chain[-1]
    target.setFocus(Qt.TabFocusReason)
    return True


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
        self.buttons = buttons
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

    def focusNextPrevChild(self, forward):
        return tab_step(self, forward)

    def focus_chain(self):
        return [self.filter, self.list, self.buttons.button(QDialogButtonBox.Ok),
                self.buttons.button(QDialogButtonBox.Cancel)]

    def selected_key(self):
        item = self.list.currentItem()
        return item.data(Qt.UserRole) if item else None


class ListDialog(QDialog):
    """قائمة قراءة: يتنقل فيها قارئ الشاشة بالأسهم عنصراً عنصراً."""

    def focusNextPrevChild(self, forward):
        return tab_step(self, forward)

    def focus_chain(self):
        return [self.list, self.buttons.button(QDialogButtonBox.Close)]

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
        self.buttons = buttons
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
        self.buttons = buttons

    def focusNextPrevChild(self, forward):
        return tab_step(self, forward)

    def focus_chain(self):
        return [self.view, self.buttons.button(QDialogButtonBox.Close)]


class DeviceVolumeRow(QWidget):
    """سطر واحد: جهاز ومزلقه. كل تغيير يُطبَّق فوراً ويُقرأ مرتجعه."""

    def __init__(self, parent, index, devices, backend, announce, on_route=None,
                 on_level=None):
        super().__init__(parent)
        self.backend = backend
        self.announce = announce
        self.on_route = on_route
        self.on_level = on_level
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

        self.btn_route = QPushButton("شغّل على الجهاز ده", self)
        self.btn_route.setAccessibleName("شغّل على الجهاز ده")
        self.btn_route.setAccessibleDescription(
            "يجعل البرنامج يبث على هذا الجهاز، وهو نفس اختيار جهاز الإخراج من Ctrl+O.")
        self.btn_route.clicked.connect(self._route)

        row.addWidget(self.combo, 3)
        row.addWidget(self.slider, 3)
        row.addWidget(self.value_label, 1)
        row.addWidget(self.btn_route, 2)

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
            # يُحفظ فوراً، لا عند الإغلاق: قد يغلق البرنامج قبل أن يضغط «إغلاق».
            if self.on_level is not None:
                self.on_level(ident, self.combo.currentText(), shown)
        else:
            self.announce("تعذر ضبط %s: %s" % (self.combo.currentText(), reason or "سبب غير معروف"))

    def restore_level(self, level):
        """يعيد مستوى محفوظاً إلى ويندوز، بلا إشعار معاودة الحفظ.

        يعيد (نجاح، المعروض، السبب).
        """
        ident = self.device_id()
        if not ident:
            return False, level, "لا جهاز"
        success, actual, reason = self.backend.set_level(ident, level)
        shown = actual if actual is not None else int(level)
        self.slider.blockSignals(True)
        self.slider.setValue(shown)
        self.slider.blockSignals(False)
        self.value_label.setText("%d%%" % shown)
        self._describe_slider(shown)
        return success, shown, reason

    def _route(self):
        name = self.combo.currentText()
        self.announce("شغّل على %s" % name)
        if self.on_route is not None:
            self.on_route(name)

    def level(self):
        return self.slider.value()


class DeviceVolumeDialog(QDialog):
    """نافذة مستوى الأجهزة: سطر لكل جهاز، بلا زر حفظ، وكل تغيير يُطبَّق فوراً."""

    MAX_ROWS = 8

    def __init__(self, parent, backend, saved_rows, announce, diag_path=None, on_route=None,
                 on_level=None, log=None):
        super().__init__(parent)
        self.backend = backend
        self.announce = announce
        self.on_route = on_route
        self.on_level = on_level
        self.log = log or (lambda message: None)
        self.rows = []
        self.setWindowTitle("مستوى الأجهزة")
        self.setMinimumWidth(720)

        outer = QVBoxLayout(self)
        intro = QLabel(
            "هذه النافذة تضبط مستوى كل جهاز إخراج في ويندوز، أي كل ما يُسمع من ذلك الجهاز. "
            "وهي لا تحدّد من أي جهاز يخرج صوت البرنامج. "
            "لتغيير جهاز خروج البرنامج اضغط «شغّل على الجهاز ده» في السطر الذي تريده، أو Ctrl+O. "
            "منزلق «صوت البرنامج» في النافذة الرئيسية يضبط صوت البرنامج وحده. "
            "الصوت الذي تسمعه = صوت البرنامج × مستوى الجهاز، فرفع أحدهما لا يلغي الآخر.",
            self,
        )
        intro.setWordWrap(True)
        intro.setAccessibleName("شرح العلاقة بين صوت البرنامج ومستوى الأجهزة")
        outer.addWidget(intro)

        self.devices = backend.devices() if backend.available else []
        if not backend.available:
            note = QLabel(self._unavailable_text(diag_path), self)
            note.setWordWrap(True)
            note.setAccessibleName(note.text())
            outer.addWidget(note)
        elif not self.devices:
            note = QLabel(
                "لا أجهزة إخراج نشطة الآن: %s" % (backend.reason or "غير معروف"), self)
            note.setWordWrap(True)
            note.setAccessibleName(note.text())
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

    def _unavailable_text(self, diag_path):
        """لماذا هذه النافذة بلا أثر، وما الذي يصلحه، بالعربية الصريحة."""
        reason = self.backend.reason or "سبب غير معروف"
        lines = [
            "مستوى الأجهزة لا يعمل الآن، فهذه النافذة لن تغيّر شيئاً.",
            "السبب: %s" % reason,
        ]
        if not getattr(self.backend, "import_ok", True):
            lines.append(
                "الحل: اكتب هذا الأمر في مجلد البرنامج ثم أعد تشغيله: "
                "python -m pip install pycaw")
        if diag_path:
            lines.append("التشخيص الكامل في هذا الملف: %s" % diag_path)
        return "\n".join(lines)

    def add_row(self, entry=None):
        if not self.devices or len(self.rows) >= self.MAX_ROWS:
            return False
        row = DeviceVolumeRow(
            self, len(self.rows) + 1, self.devices, self.backend, self.announce,
            on_route=self.on_route, on_level=self.on_level)
        if entry:
            index = row.combo.findData(entry.get("id"))
            if index < 0 and entry.get("name"):
                wanted = str(entry.get("name")).strip().lower()
                for i in range(row.combo.count()):
                    if row.combo.itemText(i).strip().lower() == wanted:
                        index = i
                        break
            if index >= 0:
                row.combo.setCurrentIndex(index)
                if entry.get("level") is not None and not entry.get("legacy"):
                    self._restore_row(row, int(entry["level"]))
        elif self.rows:
            # سطر جديد بلا اختيار محفوظ: ابدأ بجهاز مختلف عن السطر الأول إن أمكن
            row.combo.setCurrentIndex(len(self.rows) % len(self.devices))
        self.rows_box.addWidget(row)
        self.rows.append(row)
        self._wire_tab_order()
        return True

    def _restore_row(self, row, level):
        """يعيد مستوى حفظه هو لهذا الجهاز، فقط إن اختلف عمّا في ويندوز الآن."""
        current = row.level()
        if current == level:
            return
        success, shown, reason = row.restore_level(level)
        name = row.combo.currentText()
        if success:
            self.log("أُعيد المستوى المحفوظ: %s = %d%% (كان %d%%)" % (name, shown, current))
        elif reason:
            self.log("تعذر إعادة مستوى %s: %s" % (name, reason))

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

    def focusNextPrevChild(self, forward):
        return tab_step(self, forward)

    def focus_chain(self):
        """صف بصف: مربع اختيار الجهاز ثم مزلق مستواه، ثم الأزرار، ثم إغلاق."""
        chain = []
        for row in self.rows:
            chain.extend([row.combo, row.slider, row.btn_route])
        chain.extend([self.btn_add, self.btn_remove, self.btn_close])
        return chain

    def _wire_tab_order(self):
        chain = self.focus_chain()
        for first, second in zip(chain, chain[1:]):
            self.setTabOrder(first, second)

    def levels(self):
        return [
            {"id": row.device_id(), "name": row.combo.currentText(), "level": row.level()}
            for row in self.rows if row.device_id()
        ]


class RadioWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        # كل خاصية تُقرأ من معاودة تُهيَّأ هنا أولاً، قبل بناء أي شيء يمكن أن
        # يُطلق إشارة أو يقرأها. عطل «_volume_attempt غير موجود» جاء من قراءة
        # خاصية تُكتب في مسار آخر فقط.
        self._volume_attempt = 0
        self._volume_wait_started = 0.0
        self._last_logged_status = ""
        self._toggle_state = ""
        self._notified_title = ""
        self._volume_warned = False
        # يُنطق مرة واحدة أن الضبط صار على مستوى الجهاز لا على جلسة البرنامج.
        self._device_fallback_spoken = False
        self._volume_problem = ""
        self._last_volume_error = ""
        self._last_title_announce = 0.0
        self.tray = None
        self.log_lines = []
        self.cfg = load_config()
        self.bridge = Bridge()
        self.speaker = Speaker()
        self.stations = []
        self.favorites = list(self.cfg.get("favorites") or [])
        self.now_playing_text = ""
        self.rate_kbps = 0
        self.buffer_seconds = 0
        self.buffer_target = 0
        self.buffer_state = ""
        self.last_status = "متوقف"
        self.loading = False
        self.recording_started = None
        self._last_status_push = 0.0
        # لا COM عند البناء: التحكم يُنشأ عند أول حاجة، فلا يتأخر ظهور النافذة
        # ولا يمكن لعطل في الصوت أن يمنع الإقلاع.
        self._volume = None
        self.device_volume = devicevolume_mod.DeviceVolume(log=lambda m: self._engine_log(m))
        # خيط الضبط: لا COM على خيط الواجهة مع كل حركة منزلق.
        self.volume_setter = VolumeSetter(self.bridge, lambda m: self._engine_log(m))
        # سبب عطل الصوت كما يظهر في سطر الحالة. يبقى معروضاً حتى يزول العطل،
        # فالعطل الذي لا يُرى يُقرأ كبرنامج لا يستجيب.
        self.history = dict(self.cfg.get("history") or {})
        self.station_played = []
        self.announce_titles = bool(self.cfg.get("announce_titles", True))

        self.setWindowTitle("%s %s" % (APP_NAME, APP_VERSION))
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
            on_status=lambda text: emit_bridge_safely(self.bridge, "status", text),
            on_now_playing=lambda text: emit_bridge_safely(self.bridge, "now_playing", text),
            on_stats=lambda kbps, buf, target, state: emit_bridge_safely(self.bridge, "stats",
                kbps, buf, target, state),
            on_audio_started=lambda: emit_bridge_safely(self.bridge, "audio_started"),
        )
        # القرار الجديد ثلاثون ثانية. إعداد قديم محفوظ من واجهة سابقة (3..30)
        # لا يُستعمل إلا إذا اختاره هو بنفسه بعد هذا الإصدار.
        self.engine.ceiling = int(self.cfg.get("prebuffer_ceiling") or 30)
        self.engine.prebuffer = int(self.cfg.get("prebuffer") or 20)
        self.cfg["prebuffer"] = self.engine.prebuffer
        self.engine.device_name = self.cfg.get("device") or ""

        # الأوامر تُبنى قبل ربط الإشارات: أي إشارة تصل أثناء البناء تجد كل
        # الخصائص موجودة. ربطها قبل البناء كان يترك نافذة مفتوحة لعطل كهذا.
        self._build_actions()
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
        if self.cfg.get("first_run"):
            # أول تشغيل: القيم الجاهزة تُعلن مرة واحدة ثم لا تتكرر.
            self.cfg.pop("first_run", None)
            self._save_timer.start(400)
            self.bridge.announce.emit(
                "الإعدادات جاهزة: جودة اثنان وثلاثون كيلوبت، تخزين عشرون ثانية، "
                "وأقصى انتظار قبل التشغيل ثلاثون ثانية")
            self._engine_log(
                "أول تشغيل: جودة 32، تخزين 20 ثانية، أقصى انتظار 30 ثانية")
        self.bridge.logline.connect(self._append_log)
        self.bridge.status.connect(self._log_status_change)
        self.bridge.volume_result.connect(self._on_volume_result)
        self.bridge.volume_ready.connect(self._on_volume_ready)

        self.list.playRequested.connect(self.play_selected)
        self.list.itemActivated.connect(lambda _item: self.play_selected())

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._refresh_status)
        self.timer.start(10000)

        self._load_stations(self.cfg.get("country") or "MA", self.cfg.get("view") or "country")
        # بعد ظهور النافذة وبعد أن ينطلق طلب المحطات: اكتب التشخيص، وانطق العطل
        # الدائم مرة. كان يبدأ فوراً فيزاحم تحميل المحطات على جهاز بطيء.
        QTimer.singleShot(900, self._restore_levels_async)
        QTimer.singleShot(1200, self._setup_tray)
        QTimer.singleShot(1500, self._dialog_self_test)
        QTimer.singleShot(4000, self._volume_startup)
        # بعد أن يعمل حلقة الأحداث: خيط الضبط يبدأ، فلا شيء يعمل أثناء البناء.
        QTimer.singleShot(0, self.volume_setter.start)
        log("بدأ التطبيق")

    @property
    def volume(self):
        """التحكم بالصوت، يُنشأ عند أول استخدام لا عند الإقلاع."""
        if self._volume is None:
            self._volume = volume_mod.VolumeControl(log=lambda m: self._engine_log(m))
            self._volume.level = int(self.cfg.get("volume", 100) or 100)
        return self._volume

    @volume.setter
    def volume(self, value):
        self._volume = value

    def focusNextPrevChild(self, forward):
        return tab_step(self, forward)

    def focus_chain(self):
        """محطات Tab في النافذة الرئيسية: القائمة، الزر، المنزلق، زر الأجهزة، الحالة."""
        return [self.list, self.btn_toggle, self.volume_slider, self.btn_device_volume, self.status]

    # ---------------- سجل ----------------

    def _engine_log(self, message, emit=True):
        """كل سطر سجل يمر من هنا: يُكتب في الملف دائماً، ويُعرض إن كانت النافذة حيّة.

        الخيوط الخلفية (الضبط، الشبكة) قد تُسجّل بعد إغلاق النافذة، فيكون جسم
        Qt محذوفاً وemit يرفع RuntimeError داخل خيط لا يقرأه أحد.
        """
        log(message)
        if emit:
            try:
                self.bridge.logline.emit(message)
            except RuntimeError:
                pass

    def _log_status_change(self, text):
        """سطر الحالة يُسجَّل عند تغيّره فقط.

        تسجيل كل نبضة كان يكتب 827 سطر «جاري التخزين المؤقت N%» في تشغيل واحد،
        فيصير السجل غير مقروء للإنسان وللمطوّر.
        """
        if text == getattr(self, "_last_logged_status", None):
            return
        self._last_logged_status = text
        self._engine_log("حالة: %s" % text, emit=False)

    def _append_log(self, message):
        stamp = time.strftime("%H:%M:%S")
        self.log_lines.append("[%s] %s" % (stamp, message))
        if len(self.log_lines) > 800:
            del self.log_lines[:200]

    # ---------------- الصوت: التشخيص والفشل المعلن ----------------

    def volume_diag_path(self):
        return os.path.join(CONFIG_DIR, "volume-diag.txt")

    def _write_volume_diag(self, note="", scan=True):
        """يكتب ملف التشخيص ويُعيد مساره، أو نصاً فارغاً إن تعذر."""
        try:
            path = volume_mod.write_diagnostics(
                self.volume_diag_path(), self.volume, self.device_volume, note, scan)
            self._engine_log("تشخيص الصوت مكتوب في: %s" % path)
            return path
        except Exception as exc:
            self._engine_log("تعذر كتابة ملف تشخيص الصوت: %s" % exc)
            return ""

    def _setup_tray(self):
        """إشعارات النظام عند تغيّر الأغنية، بلا مكتبات إضافية.

        QSystemTrayIcon.showMessage يعرض إشعار ويندوز، ويقرأه NVDA. إن لم تكن
        صينية النظام متاحة (أو فشل إنشاؤها) ننتقل إلى سطر الحالة والسجل،
        ولا نُسقط البرنامج في أي حال.
        """
        self.tray = None
        if not sys.platform.startswith("win"):
            self._engine_log("إشعارات النظام: غير ويندوز، سأستعمل سطر الحالة")
            return
        try:
            if not QSystemTrayIcon.isSystemTrayAvailable():
                self._engine_log("إشعارات النظام: صينية النظام غير متاحة، سأستعمل سطر الحالة")
                return
            icon = self.windowIcon()
            if icon.isNull():
                icon = self.style().standardIcon(QStyle.SP_MediaVolume)
            tray = QSystemTrayIcon(icon, self)
            tray.setToolTip(APP_NAME)
            tray.setVisible(True)
            self.tray = tray
            self._engine_log("إشعارات النظام: مفعّلة")
        except Exception as exc:
            self.tray = None
            self._engine_log("إشعارات النظام: تعذر إنشاؤها (%s)، سأستعمل سطر الحالة" % exc)

    def _notify_track(self, title):
        """إشعار واحد لكل عنوان جديد: اسم المحطة ثم اسم المقطوعة."""
        title = (title or "").strip()
        if not title or title == getattr(self, "_notified_title", None):
            return
        self._notified_title = title
        station = (self.engine.station or {}).get("name") or ""
        body = "%s — %s" % (station, title) if station else title
        tray = getattr(self, "tray", None)
        if tray is not None:
            try:
                tray.showMessage(APP_NAME, body, QSystemTrayIcon.Information, 5000)
                self._engine_log("إشعار: %s" % body)
                return
            except Exception as exc:
                self._engine_log("تعذر إظهار الإشعار (%s)، سأستعمل سطر الحالة" % exc)
        self._set_status("الآن: %s" % body)
        self._engine_log("إشعار (سطر الحالة): %s" % body)

    def _dialog_self_test(self):
        """ينشئ كل نافذة مرة واحدة ويسجّل سطراً لكل صنف.

        إن أسقط صنفٌ العملية بسقوط أصلي (access violation) فلا استثناء ولا أثر:
        آخر سطر في السجل يكون اسم الصنف الذي كان يُنشأ. وإن نُشئ، فالسطر يقول ذلك.
        """
        tests = [
            ("PickDialog", lambda: PickDialog(
                self, "فحص", "فحص", [("", "الافتراضي")], "")),
            ("ListDialog", lambda: ListDialog(self, "فحص", "فحص", ["عنصر"])),
            ("TextViewDialog", lambda: TextViewDialog(self, "فحص", "نص")),
            ("DeviceVolumeDialog", lambda: DeviceVolumeDialog(
                self, self.device_volume, [], self._announce_volume,
                diag_path=self.volume_diag_path(), on_route=self._route_to_device)),
        ]
        for name, factory in tests:
            self._engine_log("فحص النوافذ: %s …" % name)
            try:
                dialog = factory()
            except Exception as exc:
                self._engine_log("فحص النوافذ: %s فشل — %s" % (name, exc))
                continue
            try:
                dialog.close()
                dialog.deleteLater()
            except Exception:
                pass
            self._engine_log("فحص النوافذ: %s سليم" % name)

    def _volume_startup(self):
        """عند الإقلاع: التشخيص مكتوب دائماً، والعطل الدائم معلن مرة واحدة."""
        # عند الإقلاع لا نمسح الأجهزة: يكفي ما يعرفه البرنامج، والمسح الكامل
        # يحدث عند التشخيص أو عند أول فشل، فلا يتأخر شيء في البداية.
        path = self._write_volume_diag("بدء التشغيل", scan=False)
        self._log_environment()
        if getattr(self.volume, "import_ok", True):
            return
        self._volume_problem = "الصوت معطّل: %s" % self._short_volume_reason()
        self._set_status(self._volume_problem)
        self._refresh_status()
        self._speak_volume_failure()
        self._engine_log("عطل الصوت عند الإقلاع: %s (التشخيص: %s)"
                         % (self.volume.reason or "بلا سبب", path or "لم يُكتب"))

    def _log_environment(self):
        """سطر واحد عند الإقلاع يكفي لتشخيص أي بلاغ لاحق."""
        try:
            import platform

            version = platform.python_version()
        except Exception:
            version = "؟"
        pycaw = getattr(self.volume, "pycaw_version", "") or "غير مثبتة"
        try:
            import comtypes

            comtypes_version = getattr(comtypes, "__version__", "مثبتة")
        except Exception as exc:
            comtypes_version = "غير مثبتة (%s)" % exc
        try:
            endpoints = len(self.device_volume.devices()) if self.device_volume.available else 0
        except Exception:
            endpoints = 0
        self._engine_log(
            "البيئة: بايثون %s | pycaw %s | comtypes %s | أجهزة الإخراج النشطة %d | "
            "مسار الصوت %s"
            % (
                version,
                pycaw,
                comtypes_version,
                endpoints,
                "متاح" if getattr(self.volume, "available", False) else "غير متاح: %s"
                % (getattr(self.volume, "reason", "") or "بلا سبب"),
            )
        )

    def _short_volume_reason(self):
        """سبب قصير لسطر الحالة: مكتبة ناقصة أو جلسة غير موجودة."""
        if not getattr(self.volume, "import_ok", True):
            return "مكتبة pycaw غير مثبتة، والصوت لا يعمل"
        return (self.volume.reason or "تحكم الصوت غير متاح").split("(")[0].strip()

    def _speak_volume_failure(self):
        """ينطق سبب العطل مرة واحدة، مع الأمر الذي يصلحه إن كانت المكتبة ناقصة."""
        if self._volume_warned:
            return
        self._volume_warned = True
        reason = self.volume.reason or "سبب غير معروف"
        if not getattr(self.volume, "import_ok", True):
            text = ("تحكم الصوت لا يعمل: مكتبة pycaw غير مثبتة. "
                    "لتثبيتها اكتب في مجلد البرنامج: python -m pip install pycaw")
        else:
            text = "تحكم الصوت لا يعمل: %s" % reason
        self.bridge.announce.emit(text)

    def _volume_failed(self, note=""):
        """فشل حقيقي في مسار الصوت: السبب في سطر الحالة، ونطق مرة، وملف تشخيص."""
        self._last_volume_error = self.volume.reason or "سبب غير معروف"
        self._volume_problem = "الصوت معطّل: %s" % self._short_volume_reason()
        self._set_status(self._volume_problem)
        self._refresh_status()
        self._speak_volume_failure()
        self._write_volume_diag(note or "فشل ضبط الصوت")

    def _volume_recovered(self):
        self._volume_problem = ""
        self._volume_warned = False

    def _route_to_device(self, name):
        """يوجّه صوت البرنامج إلى جهاز بعينه من نافذة مستوى الأجهزة."""
        if not name:
            return
        self.engine.device_name = name
        self.volume.device_hint = name
        self.cfg["device"] = name
        save_config(self.cfg)
        self._device_fallback_spoken = False
        self._engine_log("جهاز الإخراج اختير من نافذة مستوى الأجهزة: %s" % name)
        self._set_status("جهاز الإخراج: %s" % name)
        self.bridge.announce.emit("جهاز الإخراج: %s" % name)
        if self.engine.playing():
            self.reconnect()

    def _announce_volume(self, text):
        """إعلان من نافذة مستوى الأجهزة: يُنطق، ويُوثَّق إن كان فشلاً."""
        self.bridge.announce.emit(text)
        if text.startswith("تعذر"):
            self._write_volume_diag("فشل في نافذة مستوى الأجهزة: %s" % text)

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
        self.act_quality = self._action("جودة الصوت (سرعة البث)…", self.choose_quality, "Ctrl+Shift+Q")
        self.act_ceiling = self._action("أقصى انتظار قبل التشغيل…", self.choose_ceiling, "Ctrl+Shift+T")
        self.act_info = self._action("معلومات المحطة…", self.show_info, "Ctrl+I")
        self.act_folder = self._action(
            "فتح مجلد التسجيلات في Explorer", self.open_recordings, "Ctrl+J")
        self.act_vol_up = self._action("رفع الصوت", lambda: self._nudge_volume(5), "Ctrl+Up")
        self.act_vol_down = self._action("خفض الصوت", lambda: self._nudge_volume(-5), "Ctrl+Down")
        self.act_vol_diag = self._action("تشخيص الصوت", self.volume_diagnostic, "Ctrl+Shift+V")
        self.act_vol_last_error = self._action(
            "نطق آخر خطأ في الصوت", self.speak_last_volume_error, "Ctrl+Shift+E")
        self.act_open_log = self._action("فتح ملف السجل", self.open_log, "Ctrl+Shift+L")
        self.act_device_volume = self._action(
            "مستوى الأجهزة", self.open_device_volumes, "Ctrl+Shift+D")
        self.act_reconnect = self._action("إعادة الاتصال بالمحطة", self.reconnect, "F5")
        self.act_log = self._action("عرض السجل", self.show_log, "Ctrl+L")
        self.act_help = self._action("مساعدة", self.show_help, "F1")
        self.act_play_url = self._action(
            "تشغيل رابط محطة…", self.play_url, "Ctrl+Shift+U",
            "تلصق رابط المحطة (http أو https) ثم Enter، فتُشغَّل وتُحفظ في أعلى القائمة.")
        self.act_reload = self._action("إعادة تحميل قائمة المحطات", self.reload_stations, "Ctrl+R")
        self.act_quit = self._action("خروج", self.close, "Ctrl+Q")

        groups = [
            [self.act_play, self.act_stop, self.act_record, self.act_now,
             self.act_history, self.act_announce],
            [self.act_country, self.act_play_url, self.act_reload, self.act_filter,
             self.act_fav_show, self.act_fav_toggle],
            [self.act_device, self.act_buffer, self.act_ceiling, self.act_quality,
             self.act_vol_up, self.act_vol_down,
             self.act_vol_diag, self.act_vol_last_error, self.act_device_volume,
             self.act_open_log, self.act_info, self.act_folder],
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

    def closeEvent(self, event):
        """الإغلاق يوقف الخيوط قبل حذف النافذة.

        بلا هذا، خيط الضبط وخيط المحرك يرسلان إشارة إلى جسر Qt محذوف، فيرمي
        RuntimeError في الخيط ويظهر عطلاً عند الإغلاق في سجل المستخدم.
        """
        for name in ("volume_setter", "engine", "speaker"):
            target = getattr(self, name, None)
            stop = getattr(target, "stop", None)
            if callable(stop):
                try:
                    stop()
                except Exception as exc:
                    self._engine_log("تعذر إيقاف %s عند الإغلاق: %s" % (name, exc), emit=False)
        super().closeEvent(event)

    # ---------------- القوائم والمحطات ----------------

    def _load_stations(self, country_code, view="country"):
        if self.loading:
            return
        if view == "favorites":
            self.bridge.stations.emit("favorites", list(self.favorites), "")
            return
        cached = load_cached_stations(country_code)
        if cached:
            # القائمة المحفوظة تظهر قبل أي شبكة: انقطاع الشبكة لا يعني قائمة فارغة.
            self._on_stations("cache", cached, "")
            self._set_status("%d محطة محفوظة. أحدّث القائمة الآن…" % len(cached))
        else:
            self._set_status("جاري تحميل محطات الدولة…")
            self.bridge.announce.emit("جاري تحميل المحطات")
        self.loading = True

        def work():
            try:
                data = fetch_stations(country_code)
                if data:
                    save_cached_stations(country_code, data)
                emit_safely(self, "stations", "country", data, "")
            except Exception as exc:
                emit_safely(self, "stations", "country", [], str(exc))

        threading.Thread(target=work, daemon=True).start()

    def _on_stations(self, mode, data, error):
        self.loading = False
        if error:
            self._engine_log("تعذر تحميل المحطات: %s" % error)
            if not self.list.count():
                # لا شيء معروضاً: القائمة المحفوظة على القرص هي الطريق الوحيد للدخول.
                cached = load_cached_stations(self.cfg.get("country") or "MA")
                if cached:
                    self._on_stations("cache", cached, "")
                    message = ("تعذر تحديث القائمة. هذه %d محطة محفوظة، وCtrl+R يعيد المحاولة."
                               % len(cached))
                    self._set_status(message)
                    self.bridge.announce.emit(
                        "تعذر تحديث القائمة، وهذه %d محطة محفوظة" % len(cached))
                    return
                self._set_status(
                    "تعذر الوصول إلى دليل المحطات، ولا توجد قائمة محفوظة بعد. "
                    "تحقق من اتصال الإنترنت ثم اضغط Ctrl+R. التفاصيل في السجل: %s" % LOG_PATH)
                self.bridge.announce.emit(
                    "تعذر تحميل المحطات ولا توجد قائمة محفوظة، تحقق من الاتصال ثم اضغط Control R")
                return
            self._set_status(
                "تعذر تحديث القائمة. المحطات المحفوظة معروضة، وCtrl+R يعيد المحاولة.")
            self.bridge.announce.emit("تعذر تحديث القائمة، والمحطات المحفوظة معروضة")
            return
        self.stations = list(data or [])
        self.list.clear()
        for station in self.stations:
            self.list.addItem(self._item_for(station))
        if self.list.count():
            self.list.setCurrentRow(0)
            self._set_status("%d محطة. اختر بالأسهم ثم اضغط مفتاح الإدخال. كل الأوامر في قائمة السياق." % self.list.count())
        else:
            self._set_status("لا توجد محطات مدعومة لهذه الدولة. جرّب دولة أخرى من قائمة السياق.")
            self.bridge.announce.emit("لا توجد محطات مدعومة لهذه الدولة")
        self._engine_log("تم تحميل %d محطة (%s)" % (len(self.stations), mode))
        if mode != "favorites":
            self._show_custom_station()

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

    # ---------------- محطة برابط ----------------

    CUSTOM_NAME = "محطة برابط"

    @staticmethod
    def valid_station_url(text):
        """يقبل http وhttps فقط، مع منفذ ومسار، ويرفض ما سواهما."""
        raw = (text or "").strip()
        if not raw:
            return False
        try:
            parts = urllib.parse.urlsplit(raw)
        except Exception:
            return False
        if parts.scheme.lower() not in ("http", "https"):
            return False
        if not parts.netloc or " " in raw:
            return False
        return True

    def url_station(self, url):
        """نفس شكل محطة الدليل، فتمشي على مسار المحرك نفسه بلا استثناءات."""
        clean = url.strip()
        path = clean.split("?", 1)[0].lower()
        codec = "ogg" if path.endswith(".ogg") else "mp3"
        station = normalize_station({"name": self.CUSTOM_NAME, "url_resolved": clean, "codec": codec})
        station["custom"] = True
        return station

    def _custom_item_index(self):
        for row in range(self.list.count()):
            station = self.list.item(row).data(Qt.UserRole) or {}
            if station.get("custom"):
                return row
        return -1

    def _show_custom_station(self, select=False):
        """يضع «محطة برابط» في أعلى القائمة، ويحدّثها إن كانت موجودة."""
        url = (self.cfg.get("custom_url") or "").strip()
        if not url:
            return -1
        row = self._custom_item_index()
        station = self.url_station(url)
        item = self._item_for(station)
        if row >= 0:
            self.list.takeItem(row)
        self.list.insertItem(0, item)
        if select:
            self.list.setCurrentRow(0)
        return 0

    def play_url(self):
        current = self.cfg.get("custom_url") or ""
        text, ok = QInputDialog.getText(
            self,
            "تشغيل رابط محطة",
            "الصق رابط المحطة (يبدأ بـ http أو https) ثم Enter:",
            text=current,
        )
        if not ok:
            return
        url = (text or "").strip()
        if not url:
            message = "لم تكتب رابطاً"
            self._set_status(message)
            self.bridge.announce.emit(message)
            return
        if not self.valid_station_url(url):
            message = "الرابط يجب أن يبدأ بـ http أو https وأن يكون رابطاً كاملاً"
            self._set_status(message)
            self.bridge.announce.emit(message)
            self._engine_log("رابط محطة مرفوض: %s" % url)
            return
        self.cfg["custom_url"] = url
        self._save_timer.start(400)
        self._engine_log("محطة برابط محفوظة: %s" % url)
        self._show_custom_station(select=True)
        self.play_selected()

    def play_selected(self):
        station = self.current_station()
        if not station:
            self.bridge.announce.emit("لا توجد محطة محددة")
            return
        original = station
        station, quality_note = radio_engine.pick_quality(
            station, self.stations, self.cfg.get("quality") or 0)
        alternates = radio_engine.alternate_urls(station, self.stations)
        t0 = time.perf_counter()
        self.engine.play(station, alternates)
        self._set_toggle("starting")
        self.cfg["last_station"] = original
        self._save_timer.start(800)
        self._set_status("جارٍ التشغيل: %s…" % station["name"])
        self.bridge.announce.emit(
            "جارٍ التشغيل: %s%s" % (station["name"], (" — " + quality_note) if quality_note else ""))
        self.setWindowTitle("%s — %s" % (APP_NAME, station["name"]))
        self._notified_title = ""
        self._load_station_played(station)
        self._engine_log(
            "الزر: تغيّرت حالته بعد %.0f مللي من الضغط" % ((time.perf_counter() - t0) * 1000)
        )
        if quality_note:
            self._engine_log("الجودة: %s (%s)" % (quality_note, station.get("url_resolved", "")))
        if alternates:
            self._engine_log("روابط بديلة للمحطة: %d" % len(alternates))

    def stop_playback(self):
        t0 = time.perf_counter()
        self.engine.stop()
        self._set_toggle("idle")
        self.setWindowTitle("%s %s" % (APP_NAME, APP_VERSION))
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
        self.volume.device_hint = self.engine.device_name or ""
        # الضبط على خيط مستقل، والقيم الوسيطة تُستبدل بآخر قيمة.
        self.volume_setter.post(value)
        self._save_timer.start(800)
        return

    def _on_volume_result(self, ok, read_back, reason):
        """نتيجة الضبط من الخيط المستقل: هنا فقط نحدّث الواجهة."""
        self.volume.session_level = None if read_back < 0 else read_back
        if ok:
            self._volume_wait_started = 0.0
            if getattr(self.volume, "device_fallback", False) and not self._device_fallback_spoken:
                self._device_fallback_spoken = True
                name = getattr(self.volume, "device_fallback_name", "") or "الجهاز"
                self._engine_log(
                    "ضبط الصوت: مستوى الجهاز «%s» بدل جلسة البرنامج (لا جلسة لنا)" % name)
                self.bridge.announce.emit(
                    "ويندوز لم يعطِ البرنامج جلسة صوت على هذا الجهاز، "
                    "فضبطت مستوى الجهاز «%s». هذا يغيّر صوت كل البرامج عليه." % name)
            if self._volume_problem:
                self._volume_recovered()
                self._refresh_status()
            return
        self.volume.reason = reason
        if not self.engine.playing():
            # لا بث، فلا جلسة صوت لهذا البرنامج: هذا ليس عطلاً، بل ترتيب العمل.
            # كان يُسجَّل «تعذر ضبط الصوت» ويُنطق كعطل، وهو ليس عطلاً.
            self._volume_idle_hint()
            return
        if reason == volume_mod.VOLUME_WAITING:
            # لا جهاز معلن بعد: ننتظر ولا نستسلم، بحد أقصى عشرون ثانية.
            if not self._volume_wait_started:
                self._volume_wait_started = time.time()
            waited = time.time() - self._volume_wait_started
            if waited < VOLUME_WAIT_SECONDS:
                self._volume_attempt = self._volume_attempt + 1
                attempt = self._volume_attempt
                QTimer.singleShot(300, lambda: self._apply_volume_soon(attempt))
                return
            self._volume_wait_started = 0.0
            self._engine_log("تعذر ضبط الصوت: لم يصل جهاز التشغيل خلال %d ثانية"
                             % VOLUME_WAIT_SECONDS)
            self._volume_failed("ضبط الصوت: لم يصل جهاز التشغيل")
            return
        if self._volume_attempt < 3:
            # الجلسة قد تتأخر لحظة بعد بدء البث: نعيد المحاولة على الخيط المستقل.
            self._volume_attempt = self._volume_attempt + 1
            attempt = self._volume_attempt
            QTimer.singleShot(400 + 600 * attempt, lambda: self._apply_volume_soon(attempt))
            return
        self._engine_log("تعذر ضبط الصوت على %d%%: %s"
                         % (self.volume.level, self.volume.reason or "غير معروف"))
        self._volume_failed("ضبط الصوت على %d%%" % self.volume.level)

    def _on_volume_ready(self, import_ok, version, reason):
        """جاهزية مسار الصوت من خيط الضبط: تُسجَّل، وتُنطق مرة إن كانت المكتبة ناقصة."""
        self._engine_log("مسار الصوت: pycaw %s | %s"
                         % (version or "غير مثبتة", "متاح" if import_ok else (reason or "غير متاح")))
        if import_ok:
            return
        self.volume.reason = reason
        self._volume_problem = "الصوت معطّل: %s" % self._short_volume_reason()
        self._set_status(self._volume_problem)
        self._refresh_status()
        self._speak_volume_failure()

    def _volume_idle_hint(self):
        """ينبّه مرة واحدة أن الصوت يحتاج تشغيلاً أولاً، بلا سجل عطل."""
        self._engine_log("الصوت: لا جلسة قبل التشغيل، طُلب %d%%" % self.volume.level)
        self._set_status("شغّل محطة الأول عشان تتحكم في الصوت")
        if self._volume_warned:
            return
        self._volume_warned = True
        self.bridge.announce.emit("شغّل محطة الأول عشان تتحكم في الصوت")

    def open_device_volumes(self):
        """النافذة تُفتح دائماً. إن كانت المكتبة ناقصة تقول ذلك في صلبها."""
        if not self.device_volume.available:
            message = "مستوى الأجهزة غير متاح: %s" % (self.device_volume.reason or "غير معروف")
            self._engine_log(message)
            self.bridge.announce.emit(message)
            self._volume_failed("فتح نافذة مستوى الأجهزة")
        dialog = DeviceVolumeDialog(
            self,
            self.device_volume,
            self.saved_device_levels(),
            self._announce_volume,
            diag_path=self.volume_diag_path(),
            on_route=self._route_to_device,
            on_level=self.remember_device_level,
            log=self._engine_log,
        )
        dialog.exec_()
        # لا نحفظ مستويات الصفوف كلها عند الإغلاق: صف لم يلمسه يبقى بلا حفظ،
        # فلا يُفرض عليه مستوى لم يختره. ما حفظه محفوظ أصلاً عند كل ضبط.

    # ---------------- مستويات الأجهزة: ما ضبطه هو بنفسه فقط ----------------

    def saved_device_levels(self):
        """المستويات التي ضبطها هو في نافذة الأجهزة، ومعرّف كل جهاز واسمه.

        المفتاح هو معرّف الجهاز، فإن تغيّر (إعادة تثبيت تعريف) طابقنا بالاسم.
        """
        entries = self.cfg.get("device_levels") or []
        if isinstance(entries, dict):
            entries = list(entries.values())
        clean = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            try:
                level = int(round(float(entry.get("level"))))
            except Exception:
                continue
            ident = str(entry.get("id") or "")
            name = str(entry.get("name") or "")
            if not ident and not name:
                continue
            clean.append({
                "id": ident, "name": name, "level": max(0, min(100, level)),
                # بلا اسم = سطر حفظته نسخة قديمة عند الإغلاق لكل صفوف النافذة،
                # لا مستوى ضبطه هو. لا يُفرض، ويُرقّى عند أول ضبط حقيقي.
                "legacy": not name,
            })
        return clean

    def remember_device_level(self, ident, name, level):
        """يحفظ مستوى ضبطه هو بيده. لا يُحفظ شيء لجهاز لم يلمسه."""
        try:
            level = max(0, min(100, int(round(level))))
        except Exception:
            return
        entries = self.saved_device_levels()
        kept = [e for e in entries
                if not ((ident and e["id"] == ident) or (name and e["name"] == name))]
        kept.append({"id": ident or "", "name": name or "", "level": level})
        self.cfg["device_levels"] = kept
        self._engine_log("حفظ مستوى الجهاز: %s = %d%%" % (name or ident, level))
        self._save_timer.start(400)

    def restore_device_levels(self, reason="بدء التشغيل"):
        """يعيد إلى ويندوز المستويات المحفوظة، ويقرأ مرتجعها.

        جهاز غير موجود الآن يُترك محفوظاً بلا إنذار. جهاز مستواه في ويندوز
        مطابق أصلاً لا يُلمس.
        """
        entries = self.saved_device_levels()
        if not entries:
            return
        try:
            backend = devicevolume_mod.DeviceVolume(log=lambda m: self._engine_log(m))
        except Exception as exc:
            self._engine_log("تعذر إعادة مستويات الأجهزة: %s" % exc)
            return
        if not backend.available:
            self._engine_log(
                "مستويات الأجهزة المحفوظة (%d) لم تُعد الآن: %s"
                % (len(entries), backend.reason or "غير متاح"))
            return
        present = dict(backend.devices())
        by_name = {}
        for ident, name in present.items():
            by_name.setdefault((name or "").strip().lower(), ident)
        restored = same = missing = failed = legacy = 0
        for entry in entries:
            if entry.get("legacy"):
                legacy += 1
                continue
            ident = entry["id"] if entry["id"] in present else ""
            if not ident:
                ident = by_name.get((entry["name"] or "").strip().lower(), "")
            if not ident:
                missing += 1
                continue
            now = backend.get_level(ident)
            if now is None:
                failed += 1
                continue
            if now == entry["level"]:
                same += 1
                continue
            success, actual, err = backend.set_level(ident, entry["level"])
            if success:
                restored += 1
                self._engine_log(
                    "أُعيد المستوى المحفوظ: %s = %d%% (كان %d%%)"
                    % (entry["name"] or ident, actual, now))
            else:
                failed += 1
                self._engine_log(
                    "تعذر إعادة مستوى %s: %s" % (entry["name"] or ident, err))
        self._engine_log(
            "مستويات الأجهزة المحفوظة (%s): أُعيد %d، مطابق أصلاً %d، غير موجود %d، "
            "تعذر %d، من نسخة قديمة %d (لم تُفرض)"
            % (reason, restored, same, missing, failed, legacy))

    def _restore_levels_async(self):
        """الإعادة على خيط مستقل: COM لا يُهيَّأ على خيط الواجهة عند الإقلاع."""
        if not self.saved_device_levels():
            return
        if not sys.platform.startswith("win"):
            return

        def work():
            try:
                self.restore_device_levels("بدء التشغيل")
            except Exception as exc:
                self._engine_log("تعذر إعادة مستويات الأجهزة: %s" % exc)

        threading.Thread(target=work, daemon=True).start()

    def volume_diagnostic(self):
        """Ctrl+Shift+V: نفس التشخيص، منطوقاً، ومكتوباً في ملف."""
        path = self._write_volume_diag("تشخيص مطلوب من القائمة")
        report = self.volume.describe()
        devices = ""
        try:
            devices = self.device_volume.describe()
        except Exception:
            devices = ""
        self._engine_log("تشخيص الصوت: %s" % report)
        self._set_status(report)
        spoken = report
        if devices:
            spoken = "%s. %s" % (report, devices)
        if path:
            spoken = "%s. التشخيص الكامل في ملف: %s" % (spoken, path)
        self.bridge.announce.emit(spoken)

    def speak_last_volume_error(self):
        """Ctrl+Shift+E: آخر خطأ في الصوت منطوقاً، بلا بحث في ملف."""
        text = self._last_volume_error or self.volume.reason or ""
        if not text:
            self.bridge.announce.emit("لا يوجد خطأ مسجل في الصوت")
            self._set_status("لا يوجد خطأ مسجل في الصوت")
            return
        self._engine_log("آخر خطأ في الصوت: %s" % text)
        self._set_status("آخر خطأ في الصوت: %s" % text)
        self.bridge.announce.emit("آخر خطأ في الصوت: %s" % text)

    def open_log(self):
        """Ctrl+Shift+L: يفتح ملف السجل في Notepad."""
        path = LOG_PATH
        self._engine_log("فتح ملف السجل: %s" % path)
        try:
            if sys.platform.startswith("win"):
                os.startfile(path)  # type: ignore[attr-defined]
            else:
                self._set_status("ملف السجل: %s" % path)
        except Exception as exc:
            self._engine_log("تعذر فتح ملف السجل: %s" % exc)
            self._set_status("ملف السجل: %s" % path)
            self.bridge.announce.emit("تعذر فتح السجل، مساره %s" % path)

    def _nudge_volume(self, delta):
        value = max(0, min(100, self.volume_slider.value() + delta))
        self.volume_slider.setValue(value)
        self.bridge.announce.emit("الصوت %d بالمئة" % value)

    def _on_audio_started(self):
        self._set_toggle("playing")
        self.volume.device_hint = self.engine.device_name or ""
        # الجهاز الذي فُتح فعلاً، لا الذي طُلب: عليه وحده يُضبط مستوى الجهاز.
        opened = getattr(self.engine, "opened_device", None) or ("", "")
        try:
            opened_name, opened_id = opened[0], opened[1]
        except Exception:
            opened_name, opened_id = "", ""
        self.volume.set_opened_device(opened_name, opened_id)
        try:
            self.volume_setter.set_opened_device(opened_name, opened_id)
        except Exception as exc:
            self._engine_log("تعذر إبلاغ خيط الصوت بجهاز التشغيل: %s" % exc)
        self._engine_log(
            "الصوت: جهاز التشغيل المعلن للتحكم = «%s» (المعرّف %s)"
            % (opened_name or "؟", opened_id or "افتراضي")
        )
        self._apply_volume_soon(0)

    def _apply_volume_soon(self, attempt=0):
        """يطلب ضبط الصوت على الخيط المستقل بعد بدء البث.

        المحاولات تُدار من نتيجة الضبط (volume_result)، لا بحلقة تنتظر على خيط
        الواجهة، فلا تتجمد النافذة إن تأخرت الجلسة.
        """
        self._volume_attempt = attempt
        self.volume_setter.post(self.volume.level)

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
            path = self.engine.stop_recording() or ""
            duration = 0.0
            if self.recording_started:
                duration = max(0.0, time.time() - self.recording_started)
            self.recording_started = None
            size = 0
            try:
                if path and os.path.exists(path):
                    size = os.path.getsize(path)
            except Exception:
                size = 0
            self.bridge.announce.emit("تم إيقاف التسجيل")
            self._set_status("تم حفظ التسجيل: %s" % path)
            # من السجل وحده: أين الملف، وكم دام، وكم حجمه.
            self._engine_log(
                "انتهى التسجيل: %s | المدة %.1f ثانية | الحجم %d بايت"
                % (path or "بلا مسار", duration, size))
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
            self.recording_started = time.time()
            self.bridge.announce.emit("بدأ التسجيل")
            self._set_status("جاري التسجيل: %s" % os.path.basename(path))
            self._engine_log("بدأ التسجيل: %s" % path)
        else:
            self.bridge.announce.emit("تعذر بدء التسجيل")
            self._set_status("تعذر إنشاء ملف التسجيل")

    def open_recordings(self):
        """فتح مجلد التسجيلات في Explorer، بلا ماوس وبلا بحث."""
        path = recordings_dir()
        self._engine_log("فتح مجلد التسجيلات: %s" % path)
        try:
            if sys.platform.startswith("win"):
                os.startfile(path)  # type: ignore[attr-defined]
            else:
                self._set_status("مجلد التسجيلات: %s" % path)
        except Exception as exc:
            self._engine_log("تعذر فتح المجلد: %s" % exc)
            self._set_status("مجلد التسجيلات: %s" % path)
            self.bridge.announce.emit("تعذر فتح المجلد، مساره %s" % path)

    # ---------------- الاختيارات ----------------

    def choose_country(self):
        self._set_status("جاري تحميل قائمة الدول…")

        def work():
            try:
                emit_safely(self, "countries", fetch_countries(), "")
            except Exception as exc:
                emit_safely(self, "countries", [], str(exc))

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
                emit_safely(self, "devices", self.engine.devices(), "")
            except Exception as exc:
                emit_safely(self, "devices", [], str(exc))

        threading.Thread(target=work, daemon=True).start()

    def _show_device_dialog(self, names, error):
        if error:
            self._set_status("تعذر قراءة أجهزة الإخراج: %s" % error)
            self.bridge.announce.emit("تعذر قراءة أجهزة الإخراج")
            return
        rows = [("", "الجهاز الافتراضي في النظام")]
        states = {}
        endpoints = []
        try:
            if self.device_volume.available:
                endpoints = self.device_volume.render_endpoints()
        except Exception as exc:
            self._engine_log("تعذر قراءة كل أجهزة الإخراج: %s" % exc)
        if endpoints:
            # كل نقاط الإخراج، ومنها Voicemeeter وVB-Cable، والمعطّلة معلَّمة لا مخفية.
            for _ident, name, state in endpoints:
                if name in states:
                    continue
                states[name] = state
                rows.append((name, name if state == "نشط" else "%s — %s" % (name, state)))
        else:
            rows.extend((n, n) for n in names)
        dialog = PickDialog(self, "جهاز الإخراج", "اختر جهاز الإخراج ثم Enter", rows, self.engine.device_name or "")
        if dialog.exec_() == QDialog.Accepted:
            name = dialog.selected_key()
            if name is None:
                return
            self.engine.device_name = name or ""
            self.volume.device_hint = self.engine.device_name
            self.cfg["device"] = self.engine.device_name
            save_config(self.cfg)
            label = name or "الجهاز الافتراضي"
            self.bridge.announce.emit("جهاز الإخراج: %s" % label)
            self._set_status("جهاز الإخراج: %s" % label)
            state = states.get(name)
            if state and state != "نشط":
                self._engine_log("جهاز الإخراج المختار %s حالته في ويندوز: %s" % (name, state))
                self.bridge.announce.emit(
                    "تنبيه: «%s» %s في ويندوز، فلن يخرج منه صوت حتى تفعّله" % (name, state))
            if self.engine.playing():
                self.reconnect()

    QUALITY_OPTIONS = [
        (0, "تلقائي: أفضل نسخة يجدها الدليل"),
        (128, "128 كيلوبت: أعلى جودة، وأكثر بيانات"),
        (96, "96 كيلوبت: جودة عالية جداً"),
        (64, "64 كيلوبت: جودة عالية واستهلاك أقل"),
        (48, "48 كيلوبت: جودة جيدة للكلام والموسيقى الخفيفة"),
        (32, "32 كيلوبت: صوت واضح للكلام، واستهلاك قليل"),
        (24, "24 كيلوبت: كلام مفهوم، وجرس الصوت أضعف"),
        (16, "16 كيلوبت: كلام مفهوم بالكاد، وضعف واضح في الجرس"),
        (8, "8 كيلوبت: أقل ما يدعمه MP3 — كلام متعب وغير صالح للموسيقى"),
    ]

    def choose_quality(self):
        """سرعة البث التي يريدها: محفوظة، وتُطبَّق على المحطة القادمة.

        المقايضة بصوت مسموع: كل تخفيض يقلل البيانات والتقطيع، ويضعف نقاء الصوت.
        ولا نخفض الجودة تلقائياً: الاختيار له، وما يحدث يُعلن.
        """
        items = [label for _value, label in self.QUALITY_OPTIONS]
        current = int(self.cfg.get("quality") or 0)
        index = 0
        for i, (value, _label) in enumerate(self.QUALITY_OPTIONS):
            if value == current:
                index = i
                break
        label, ok = QInputDialog.getItem(
            self, "جودة الصوت (سرعة البث)",
            "اختر سرعة البث التي تريدها:\n\n"
            "السرعة الأعلى: صوت أنقى وبيانات أكثر.\n"
            "السرعة الأقل: استهلاك أقل للشبكة، وتقطيع أقل على الرابط الضعيف.\n"
            "للكلام: من 32 إلى 64 كيلوبت مفهوم وواضح. "
            "من 24 إلى 16 كيلوبت يُفهم لكن جرس الصوت يضعف. "
            "8 كيلوبت أقل ما يدعمه MP3: كلام متعب وغير صالح للموسيقى.\n"
            "لا يوجد تحت 8: لا صيغة صوت تعمل هناك (MP3 يتوقف عند 8، وOpus عند 6).\n"
            "إذا لم تكن للمحطة نسخة بهذه السرعة، تُشغَّل بأقرب سرعة أقل منها ويُعلن ذلك.\n"
            "الاختيار محفوظ ويُطبَّق على المحطة القادمة:",
            items, index, False)
        if not ok:
            return
        value = 0
        for candidate, text in self.QUALITY_OPTIONS:
            if text == label:
                value = candidate
                break
        self.cfg["quality"] = value
        save_config(self.cfg)
        name = "تلقائي" if not value else "%d كيلوبت" % value
        self._engine_log("جودة الصوت المختارة: %s" % name)
        self._set_status("جودة الصوت: %s" % name)
        if self.engine.playing():
            self.bridge.announce.emit(
                "جودة الصوت %s. تُطبَّق على المحطة القادمة." % name)
        else:
            self.bridge.announce.emit("جودة الصوت %s" % name)

    def choose_ceiling(self):
        """أقصى انتظار قبل أن يبدأ الصوت بما وصل: بين 5 و120 ثانية.

        بلا سقف، الخط الضعيف يعني انتظاراً لا ينتهي وصمتاً كاملاً. بالسقف،
        يبدأ الصوت بما في المخزن ويُعلن ذلك، ثم يكبر المخزن وحده إن أمكن.
        """
        value, ok = QInputDialog.getInt(
            self, "أقصى انتظار قبل التشغيل",
            "كم ثانية ينتظر البرنامج قبل أن يبدأ الصوت بما وصل؟ (من 5 إلى 120)\n\n"
            "إن لم يكتمل المخزن في هذه المدة، يبدأ الصوت بما فيه ويقول ذلك، "
            "فلا يبقى صامتاً أبداً.\n"
            "السقف قصير = يبدأ أسرع ولو كان المخزن ناقصاً. "
            "والسقف طويل = ينتظر أكثر أملاً في مخزن كامل.\n"
            "القيمة محفوظة، وتُطبَّق على المحطة القادمة:",
            int(self.engine.ceiling), 5, 120, 5,
        )
        if not ok:
            return
        value = int(value)
        self.engine.ceiling = value
        self.cfg["prebuffer_ceiling"] = value
        save_config(self.cfg)
        self._engine_log("أقصى انتظار قبل التشغيل: %d ثانية" % value)
        self._set_status("أقصى انتظار قبل التشغيل: %d ثانية" % value)
        if self.engine.playing():
            self.bridge.announce.emit(
                "أقصى انتظار قبل التشغيل %d ثانية. تُطبَّق على المحطة القادمة." % value)
        else:
            self.bridge.announce.emit("أقصى انتظار قبل التشغيل %d ثانية" % value)

    def choose_prebuffer(self):
        """مدة التخزين قبل أول صوت: من 5 إلى 60 ثانية، وتُحفظ فوراً.

        المقايضة: كل ثانية زيادة تعني انتظاراً أطول قبل أن تسمع، ومقاومة أكبر
        للتقطيع. خمس ثوان تبدأ سريعاً وتتقطع على رابط سيئ، وستون ثانية تتحمل
        انقطاعاً طويلاً لكنها تجعل الانتقال بين المحطات بطيئاً.
        """
        value, ok = QInputDialog.getInt(
            self, "مدة التخزين قبل التشغيل",
            "كم ثانية يجمعها البرنامج قبل أن يُسمع الصوت؟ (من 5 إلى 60)\n\n"
            "كل ثانية زيادة = انتظار أطول قبل الصوت، وتقطيع أقل.\n"
            "خمس ثوان تبدأ فوراً وتتقطع على الشبكة الضعيفة، وستون ثانية تتحمل انقطاعاً طويلاً "
            "لكن الانتقال بين المحطات يصير بطيئاً.\n"
            "القيمة محفوظة، وتُطبَّق على المحطة القادمة:",
            int(self.engine.prebuffer), 5, 60, 5,
        )
        if not ok:
            return
        value = int(value)
        self.engine.prebuffer = value
        self.cfg["prebuffer"] = value
        self.cfg["prebuffer_chosen"] = True
        save_config(self.cfg)
        self._engine_log("مدة التخزين قبل التشغيل: %d ثانية" % value)
        self._set_status("التخزين قبل التشغيل: %d ثانية" % value)
        if self.engine.playing():
            self.bridge.announce.emit(
                "التخزين قبل التشغيل %d ثانية. تُطبَّق على المحطة القادمة." % value)
        else:
            self.bridge.announce.emit("التخزين قبل التشغيل %d ثانية" % value)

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
            "أقصى انتظار قبل التشغيل: %d ثانية" % int(getattr(self.engine, "ceiling", 20)),
            "جودة الصوت المختارة: %s" % (
                "تلقائي" if not int(self.cfg.get("quality") or 0)
                else "%d كيلوبت" % int(self.cfg.get("quality") or 0)),
            "مرات تبديل الرابط: %d" % getattr(self.engine, "mirror_switches", 0),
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
                emit_bridge_safely(self.bridge, "played", (key, titles))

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
            "راديو التنين، الإصدار %s\n\n" % APP_VERSION
            + "كيف تستخدم راديو التنين\n\n"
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
            "9. الصوت: بعد الزر منزلق «صوت البرنامج». انتقل إليه بزر Tab ثم ارفعه أو اخفضه بالأسهم، وHome وEnd للأقصى والأدنى. ومن أي مكان: Ctrl+Up وCtrl+Down.\n"
            "10. مدة التخزين قبل التشغيل: Ctrl+T، من 5 إلى 60 ثانية، محفوظة. "
            "الزيادة تعني انتظاراً أطول وتقطيعاً أقل.\n"
            "10ج. أقصى انتظار قبل التشغيل: Ctrl+Shift+T، من 5 إلى 120 ثانية. "
            "إن لم يكتمل المخزن في هذه المدة يبدأ الصوت بما فيه ويُعلن ذلك.\n"
            "10ب. جودة الصوت: Ctrl+Shift+Q، تختار 128 أو 64 أو 32 أو 16 كيلوبت أو تلقائي. "
            "محفوظة، وتُطبَّق على المحطة القادمة. السرعة الأقل تستهلك شبكة أقل وتتقطع أقل، "
            "وصوت الكلام يبقى مفهوماً.\n"
            "10أ. مستوى الجهاز نفسه (كل ما يُسمع من الجهاز) من زر «مستوى الأجهزة» أو Ctrl+Shift+D.\n"
            "11. إذا لم يعمل الصوت: Ctrl+Shift+V يقول السبب بصوت NVDA ويكتب تشخيصاً كاملاً في %APPDATA%\\RadioDragon\\volume-diag.txt. وإن قال إن مكتبة pycaw غير مثبتة، اكتب في مجلد البرنامج: python -m pip install pycaw ثم أعد التشغيل.\n"
            "12. سجل البرنامج في %APPDATA%\\RadioDragon\\app.log: Ctrl+Shift+L يفتحه في Notepad، وCtrl+Shift+E ينطق آخر خطأ في الصوت.\n"
            "13. كل الأوامر موجودة في قائمة السياق، ومفتاحها معروض بجانب اسمها.\n"
            "14. للتنقل بين القائمة وسطر الحالة استخدم Tab، لكنك لا تحتاج ذلك: كل الأوامر في قائمة السياق.\n"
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
        self._notify_track(text)
        if self.announce_titles and time.time() - self._last_title_announce > 20:
            self._last_title_announce = time.time()
            self.bridge.announce.emit("الآن: %s" % text)

    def _on_stats(self, kbps, buffer_seconds, target_seconds=0, state=""):
        self.rate_kbps = kbps
        self.buffer_seconds = buffer_seconds
        self.buffer_target = target_seconds
        self.buffer_state = state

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
            if self.buffer_seconds or self.buffer_target:
                if self.buffer_target:
                    extra.append("المخزن: %d من %d ث" % (self.buffer_seconds, self.buffer_target))
                else:
                    extra.append("المخزن: %d ث" % self.buffer_seconds)
            if self.buffer_state:
                extra.append("حالة المخزن: %s" % self.buffer_state)
            if self.engine.recording():
                extra.append("تسجيل جارٍ")
            if self.engine.reconnects:
                extra.append("إعادة اتصال: %d" % self.engine.reconnects)
            if self._volume_problem:
                extra.append(self._volume_problem)
            if extra:
                lines.append(" · ".join(extra))
        else:
            lines.append(self.last_status or "متوقف")
            if self._volume_problem:
                lines.append(self._volume_problem)
        self._write_status("\n".join(line for line in lines if line))
        self._update_toggle()

    def closeEvent(self, event):
        try:
            self.volume_setter.stop()
        except Exception:
            pass
        try:
            self.engine.stop()
        except Exception:
            pass
        self.cfg["view"] = self.cfg.get("view") or "country"
        save_config(self.cfg)
        super().closeEvent(event)


def install_qt_message_filter():
    """يكتم ضجيج Qt غير المؤثر ويحوّل الباقي إلى السجل بدل الشاشة.

    رسالة «QFontDatabase: Cannot find font directory … Qt no longer ships fonts»
    تتكرر عشرات المرات وهي لا تعني عطلاً في البرنامج. من يقرأ الشاشة بقارئ
    شاشة يظنها عطلاً، ومن يرسل السجل يملؤه بها. تُسجّل مرة واحدة، وما عداها يُسجّل كما هو.
    """
    try:
        from PyQt5.QtCore import qInstallMessageHandler
    except Exception:
        return
    seen = set()

    def handler(mode, context, message):
        text = str(message or "")
        if ("QFontDatabase" in text or "no longer ships fonts" in text
                or "Cannot find font directory" in text):
            if "fonts" in seen:
                return
            seen.add("fonts")
            log("ملاحظة Qt غير مؤثرة (لن تتكرر في هذا التشغيل): %s" % text)
            return
        log("Qt: %s" % text)

    qInstallMessageHandler(handler)


def install_thread_excepthook():
    """عطل في خيط لا يُطبع ولا يُسجَّل كان يقتل البرنامج بصمت."""

    def hook(args):
        try:
            log("عطل في خيط %s: %s" % (
                getattr(args.thread, "name", "؟"),
                "".join(traceback.format_exception(
                    args.exc_type, args.exc_value, args.exc_traceback))))
        except Exception:
            pass

    try:
        threading.excepthook = hook
    except Exception:
        pass


def main():
    setup_logging()
    install_qt_message_filter()
    install_thread_excepthook()
    import atexit

    atexit.register(lambda: log("انتهى البرنامج (خروج عادي)"))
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
    try:
        window = RadioWindow()
    except BaseException:
        import traceback

        detail = traceback.format_exc()
        log("فشل بناء النافذة: %s" % detail)
        try:
            QMessageBox.critical(
                None,
                "تعذر تشغيل راديو التنين",
                "توقف البرنامج قبل أن تظهر نافذته.\n\n%s\n\nالسجل: %s"
                % ("\n".join(detail.strip().splitlines()[-8:]), LOG_PATH),
            )
        except Exception:
            pass
        return 1
    window.show()
    # مرجع صريح: نافذة بلا مرجع قد تُجمع فيخرج البرنامج بلا رسالة.
    app.window = window
    log("الإصدار: %s" % APP_VERSION)
    log("النافذة ظاهرة، بدأت حلقة الأحداث")
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
