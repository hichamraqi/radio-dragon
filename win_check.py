# -*- coding: utf-8 -*-
"""فحص ما لا يمكن فحصه إلا على ويندوز: جلسة الصوت الحقيقية، ومنطق التحكم، والزر.

يُشغَّل على GitHub Actions (windows-latest) قبل أي إصدار، ويُشغَّل عند الحاجة
بأمر واحد على جهاز المستخدم:  python win_check.py

النتيجة تُطبع بالعربية والإنجليزية، وتُخرج رمز 1 عند أي فشل حقيقي.
"""

import math
import os
import struct
import sys
import tempfile
import threading
import time
import traceback
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
# في المستودع يعيش الكود في app/، وعلى جهاز المستخدم في نفس مجلد الفحص.
for _path in (HERE, os.path.join(HERE, "app")):
    if os.path.isdir(_path) and _path not in sys.path:
        sys.path.append(_path)

FAILURES = []
SKIPS = []


def head(text):
    print("\n=== %s ===" % text, flush=True)


def ok(name, detail=""):
    print("PASS  %s%s" % (name, ("  " + detail) if detail else ""), flush=True)


def fail(name, detail=""):
    print("FAIL  %s%s" % (name, ("  " + detail) if detail else ""), flush=True)
    FAILURES.append(name)


def skip(name, detail=""):
    print("SKIP  %s%s" % (name, ("  " + detail) if detail else ""), flush=True)
    SKIPS.append(name)


def watchdog(seconds):
    def _boom():
        print("FAIL  المهلة %d ثانية انتهت، أوقفت الفحص" % seconds, flush=True)
        os._exit(1)

    timer = threading.Timer(seconds, _boom)
    timer.daemon = True
    timer.start()
    return timer


# ---------------------------------------------------------------- البيئة

def env_report():
    head("البيئة")
    print("platform: %s" % sys.platform)
    print("python: %s" % sys.version.replace("\n", " "))
    for name in ("pycaw", "comtypes", "psutil", "miniaudio", "PyQt5"):
        try:
            mod = __import__(name)
            print("%s: %s" % (name, getattr(mod, "__version__", "?")))
        except Exception as exc:
            print("%s: غير متاح (%s)" % (name, exc))
    if not sys.platform.startswith("win"):
        skip("كل الفحوص الويندوزية", "هذا ليس ويندوز")
        return False
    return True


# ---------------------------------------------------------------- pycaw الحقيقي

def pycaw_surface():
    head("واجهة pycaw الحقيقية")
    try:
        from pycaw.pycaw import AudioUtilities
        from pycaw.utils import AudioSession
        from pycaw.api.audiopolicy import IAudioSessionControl2
    except Exception as exc:
        fail("استيراد pycaw", str(exc))
        return None
    checks = [
        ("AudioUtilities.GetAllSessions", hasattr(AudioUtilities, "GetAllSessions")),
        ("AudioUtilities.GetAllDevices", hasattr(AudioUtilities, "GetAllDevices")),
        ("AudioSession.ProcessId", hasattr(AudioSession, "ProcessId")),
        ("AudioSession.SimpleAudioVolume", hasattr(AudioSession, "SimpleAudioVolume")),
        ("AudioSession.InstanceIdentifier", hasattr(AudioSession, "InstanceIdentifier")),
        ("AudioSession.State", hasattr(AudioSession, "State")),
        ("IAudioSessionControl2", IAudioSessionControl2 is not None),
    ]
    for name, present in checks:
        (ok if present else fail)("واجهة %s" % name)
    try:
        devices = AudioUtilities.GetAllDevices()
        print("أجهزة الإخراج/الإدخال: %d" % len(devices))
        for dev in devices[:6]:
            print("   - %s (%s)" % (getattr(dev, "FriendlyName", "?"), getattr(dev, "state", "?")))
    except Exception as exc:
        fail("قراءة الأجهزة", str(exc))
        devices = []
    try:
        sessions = AudioUtilities.GetAllSessions()
        print("جلسات الجهاز الافتراضي: %d" % len(sessions))
    except Exception as exc:
        print("جلسات الجهاز الافتراضي: تعذرت القراءة (%s)" % exc)
    return AudioUtilities


def render_endpoint_exists():
    try:
        from pycaw.pycaw import AudioUtilities

        speakers = AudioUtilities.GetSpeakers()
        return speakers is not None
    except Exception as exc:
        print("لا نقطة إخراج افتراضية: %s" % exc)
        return False


# ---------------------------------------------------------------- الاختبار الحقيقي

def make_wav(seconds=3.0):
    path = os.path.join(tempfile.gettempdir(), "radio_dragon_tone.wav")
    rate = 22050
    with wave.open(path, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        frames = bytearray()
        for i in range(int(rate * seconds)):
            frames += struct.pack("<h", int(2500 * math.sin(2 * math.pi * 440 * i / rate)))
        handle.writeframes(bytes(frames))
    return path


def real_roundtrip(volume_mod):
    """يُشغّل صوتاً من هذه العملية، ثم يضبط جلسة البرنامج ويقرأها مرتجعة."""
    head("جلسة صوت حقيقية: ضبط وقراءة مرتجعة")
    import miniaudio

    path = make_wav()
    logs = []
    control = volume_mod.VolumeControl(log=lambda m: logs.append(m))
    print("available قبل التشغيل: %s (%s)" % (control.available, control.reason))

    device = None
    try:
        device = miniaudio.PlaybackDevice()
        device.start(miniaudio.stream_file(path))
    except Exception as exc:
        skip("دورة الضبط الحقيقية", "تعذر فتح جهاز صوت على هذا الجهاز: %s" % exc)
        return

    try:
        time.sleep(1.0)
        found = control.ensure(3.0)
        if not found:
            fail("العثور على جلسة البرنامج", control.describe())
            return
        ok("العثور على جلسة البرنامج", control.last_result)

        mismatches = []
        for target in (80, 50, 20, 65):
            started = time.perf_counter()
            control.set(target)
            took = (time.perf_counter() - started) * 1000
            read_back = control.session_level
            line = "طلب %d%% -> قراءة %s%% في %.0f مللي" % (target, read_back, took)
            if read_back is None or abs(read_back - target) > 2:
                mismatches.append(line)
                fail("ضبط %d%%" % target, line + "  " + control.reason)
            else:
                ok("ضبط %d%%" % target, line)

        # الجلسة بعد إعادة تشغيل الجهاز: يجب أن تُعاد وتُضبط من جديد
        device.stop()
        device.close()
        device = None
        time.sleep(0.5)
        try:
            device = miniaudio.PlaybackDevice()
            device.start(miniaudio.stream_file(path))
            time.sleep(1.0)
            control.set(35)
            if control.session_level is not None and abs(control.session_level - 35) <= 2:
                ok("ضبط بعد إعادة فتح الجهاز", "قراءة %s%%" % control.session_level)
            else:
                fail("ضبط بعد إعادة فتح الجهاز", control.describe())
        except Exception as exc:
            skip("ضبط بعد إعادة فتح الجهاز", str(exc))
        if mismatches:
            print("مواضع اختلاف: %s" % "; ".join(mismatches))
        print("تقرير: %s" % control.describe())
        if logs:
            print("سجل المكتبة: %s" % " / ".join(logs[:5]))
    finally:
        if device is not None:
            try:
                device.stop()
                device.close()
            except Exception:
                pass


# ---------------------------------------------------------------- منطق مع pycaw مزيّف

def logic_tests(volume_mod):
    head("منطق التحكم (pycaw مزيّف)")
    import types

    # المنطق لا يعتمد على ويندوز، لكن volume.py يرفض العمل على غير ويندوز،
    # فنُوهمه أنه عليها حتى تعمل هذه الفحوص على أي نظام.
    real_platform = sys.platform

    class WinPlatform(str):
        def startswith(self, prefix, *args):
            if prefix == "win":
                return True
            return real_platform.startswith(prefix, *args)

    sys.platform = WinPlatform("win32")
    try:
        _logic_body()
    finally:
        sys.platform = real_platform


def _logic_body():
    import types

    PID = os.getpid()

    class Ctl:
        def __init__(self, volume=1.0, mute=False, dead=False, ignore=False):
            self.volume, self.mute, self.dead, self.ignore = volume, mute, dead, ignore

        def GetMasterVolume(self):
            if self.dead:
                raise OSError("dead session")
            return self.volume

        def SetMasterVolume(self, level, ctx):
            if self.dead:
                raise OSError("dead session")
            if not self.ignore:
                self.volume = level

        def SetMute(self, flag, ctx):
            if not self.dead:
                self.mute = flag

        def GetMute(self):
            return self.mute

    class Session:
        def __init__(self, ctl, ident="s1", state=1, pid=PID):
            self._ctl, self.InstanceIdentifier, self.State, self.ProcessId = ctl, ident, state, pid

        @property
        def SimpleAudioVolume(self):
            return self._ctl

    class Control2:
        def __init__(self, session):
            self._s = session

        def GetProcessId(self):
            return self._s.ProcessId

        def GetSessionInstanceIdentifier(self):
            return self._s.InstanceIdentifier

        def GetState(self):
            return self._s.State

        def QueryInterface(self, iid):
            return self._s._ctl

    class Enumerator:
        def __init__(self, sessions):
            self._sessions = sessions

        def GetCount(self):
            return len(self._sessions)

        def GetSession(self, index):
            return Control2(self._sessions[index])

    class Manager:
        def __init__(self, sessions):
            self._sessions = sessions

        def GetSessionEnumerator(self):
            return Enumerator(self._sessions)

    class Device:
        def __init__(self, sessions):
            self.AudioSessionManager = Manager(sessions)

    class Utilities:
        default = []
        devices = []
        raise_default = False

        @classmethod
        def GetAllSessions(cls):
            if cls.raise_default:
                raise OSError("COM error")
            return list(cls.default)

        @classmethod
        def GetAllDevices(cls):
            return list(cls.devices)

    def install(default=None, devices=None, raise_default=False):
        Utilities.default = list(default or [])
        Utilities.devices = list(devices or [])
        Utilities.raise_default = raise_default
        pkg = types.ModuleType("pycaw")
        pkg.__version__ = "fake"
        inner = types.ModuleType("pycaw.pycaw")
        inner.AudioUtilities = Utilities
        utils = types.ModuleType("pycaw.utils")
        utils.AudioSession = Session
        api = types.ModuleType("pycaw.api")
        policy = types.ModuleType("pycaw.api.audiopolicy")
        policy.IAudioSessionControl2 = object
        for name, mod in (
            ("pycaw", pkg), ("pycaw.pycaw", inner), ("pycaw.utils", utils),
            ("pycaw.api", api), ("pycaw.api.audiopolicy", policy),
        ):
            sys.modules[name] = mod

    def fresh():
        sys.modules.pop("volume", None)
        import importlib

        return importlib.import_module("volume")

    # 1) الجلسة على جهاز غير افتراضي
    ctl = Ctl()
    install(default=[], devices=[Device([Session(ctl, "dev2")])])
    v = fresh().VolumeControl(log=lambda m: None)
    v.set(35)
    (ok if abs(ctl.volume - 0.35) < 0.01 else fail)("جلسة على جهاز ثانٍ", "volume=%.2f" % ctl.volume)

    # 2) الضبط بلا أثر يُكتشف
    ctl2 = Ctl(ignore=True)
    install(default=[Session(ctl2)], devices=[])
    v2 = fresh().VolumeControl(log=lambda m: None)
    (ok if v2.set(40) is False else fail)("ضبط بلا أثر يُكتشف", v2.reason)

    # 3) الكتم يُرفع
    ctl3 = Ctl(volume=0.9, mute=True)
    install(default=[Session(ctl3)], devices=[])
    v3 = fresh().VolumeControl(log=lambda m: None)
    v3.set(70)
    (ok if (not ctl3.mute and abs(ctl3.volume - 0.70) < 0.01) else fail)(
        "رفع الكتم عند الضبط", "mute=%s" % ctl3.mute)

    # 4) المستوى المطلوب لا يُستبدل بمستوى الجلسة (العطل الأصلي)
    ctl4 = Ctl(volume=1.0)
    install(default=[], devices=[])
    v4 = fresh().VolumeControl(log=lambda m: None)
    v4.level = 30
    install(default=[Session(ctl4)], devices=[])
    v4.apply()
    (ok if abs(ctl4.volume - 0.30) < 0.01 else fail)(
        "المستوى المطلوب يغلب مستوى الجلسة", "volume=%.2f" % ctl4.volume)

    # 5) جلسة ميتة تُستبدل
    old, new = Ctl(volume=0.5), Ctl(volume=1.0)
    install(default=[Session(old, "old")], devices=[])
    v5 = fresh().VolumeControl(log=lambda m: None)
    old.dead = True
    install(default=[Session(new, "new")], devices=[])
    v5.set(80)
    (ok if abs(new.volume - 0.80) < 0.01 else fail)("جلسة ميتة تُستبدل", "new=%.2f" % new.volume)

    # 6) فشل قراءة الجهاز الافتراضي
    ctl6 = Ctl()
    install(default=[], devices=[Device([Session(ctl6)])], raise_default=True)
    v6 = fresh().VolumeControl(log=lambda m: None)
    v6.set(45)
    (ok if abs(ctl6.volume - 0.45) < 0.01 else fail)("فشل الجهاز الافتراضي لا يمنع الضبط")

    # 7) بلا جلسة: وصف عربي
    install(default=[], devices=[])
    v7 = fresh().VolumeControl(log=lambda m: None)
    desc = v7.describe()
    (ok if (v7.set(50) is False and "لا جلسة" in desc) else fail)("بلا جلسة: تقرير عربي", desc[:70])


# ---------------------------------------------------------------- الواجهة والزر

def ui_tests():
    head("الواجهة: الزر والمنزلق")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt5.QtWidgets import QApplication
    import radio_dragon

    app = QApplication.instance() or QApplication([])
    window = radio_dragon.RadioWindow()

    class FakeEngine:
        def __init__(self):
            self.station = None
            self.prebuffer = 5
            self.device_name = ""
            self.reconnects = 0
            self.rebuilds = 0
            self.playing_flag = False

        def playing(self):
            return self.playing_flag

        def play(self, station):
            self.station = station
            self.playing_flag = True

        def stop(self):
            self.playing_flag = False

        def recording(self):
            return False

        def start_recording(self, path):
            return True

        def stop_recording(self):
            return ""

        def devices(self):
            return []

    class FakeVolume:
        def __init__(self):
            self.level = 100
            self.reason = ""
            self.available = True
            self.calls = []

        def set(self, value):
            self.level = value
            self.calls.append(value)
            return True

        def apply(self):
            return True

        def refresh(self):
            return True

        def get(self):
            return self.level

        def describe(self):
            return "fake volume"

    window.engine = FakeEngine()
    window.volume = FakeVolume()
    if window.list.count() == 0:
        window.list.addItem("محطة تجريبية")
        window.list.item(0).setData(0x0100, {"name": "محطة تجريبية", "url_resolved": "http://x/y.mp3", "codec": "mp3"})
    window.list.setCurrentRow(0)

    started = time.perf_counter()
    window.toggle_playback()
    after_start = time.perf_counter()
    text = window.btn_toggle.text()
    name = window.btn_toggle.accessibleName()
    took_ms = (after_start - started) * 1000
    if text.startswith("جارٍ") and "جارٍ" in name and took_ms < 150:
        ok("الزر يتغيّر فوراً عند التشغيل", "%.0f مللي، النص: %s" % (took_ms, text))
    else:
        fail("الزر يتغيّر فوراً عند التشغيل", "%.0f مللي، النص: %s، الاسم: %s" % (took_ms, text, name))

    window._set_toggle("playing")
    (ok if window.btn_toggle.text() == "إيقاف" else fail)("حالة التشغيل: النص «إيقاف»", window.btn_toggle.text())
    (ok if "إيقاف" in window.btn_toggle.accessibleName() else fail)(
        "حالة التشغيل: اسم NVDA", window.btn_toggle.accessibleName())

    started = time.perf_counter()
    window.toggle_playback()
    took_ms = (time.perf_counter() - started) * 1000
    if window.btn_toggle.text() == "تشغيل" and took_ms < 150:
        ok("الزر يعود فوراً عند الإيقاف", "%.0f مللي" % took_ms)
    else:
        fail("الزر يعود فوراً عند الإيقاف", "%.0f مللي، النص: %s" % (took_ms, window.btn_toggle.text()))

    window.volume_slider.setValue(45)
    label = window.volume_label.text()
    accessible = window.volume_label.accessibleName()
    if "45" in label and "45" in accessible:
        ok("المنزلق: التسمية والاسم المعلن", "%s / %s" % (label, accessible))
    else:
        fail("المنزلق: التسمية والاسم المعلن", "%s / %s" % (label, accessible))

    window._nudge_volume(5)
    (ok if window.volume_slider.value() == 50 else fail)(
        "المنزلق: خطوة الأسهم", "value=%d" % window.volume_slider.value())

    if window.volume.calls and 45 in window.volume.calls:
        ok("المنزلق يمرّر القيمة إلى التحكم بالصوت", str(window.volume.calls[-3:]))
    else:
        fail("المنزلق يمرّر القيمة إلى التحكم بالصوت", str(window.volume.calls))

    report = window.volume.describe()
    (ok if report else fail)("تشخيص الصوت يعمل", report[:40])

    window.engine.stop()
    window.close()
    app.processEvents()


# ---------------------------------------------------------------- التشغيل

def main():
    watchdog(600)
    print("فحص راديو التنين على ويندوز", flush=True)
    is_windows = env_report()
    import volume as volume_mod

    if is_windows:
        pycaw_surface()
        if render_endpoint_exists():
            real_roundtrip(volume_mod)
        else:
            skip("دورة الضبط الحقيقية", "لا نقطة إخراج صوتية على هذا الجهاز")
            control = volume_mod.VolumeControl(log=lambda m: None)
            print("سلوك بلا جهاز: available=%s reason=%s" % (control.available, control.reason))
            print("تقرير: %s" % control.describe())
            if control.set(50) is not False:
                fail("بلا جلسة: set يجب أن يعيد False")
            else:
                ok("بلا جلسة: set يعيد False بلا استثناء")

    logic_tests(volume_mod)

    try:
        ui_tests()
    except Exception:
        fail("فحص الواجهة", traceback.format_exc(limit=3))

    head("النتيجة")
    print("فشل: %d" % len(FAILURES))
    if FAILURES:
        for name in FAILURES:
            print("  - %s" % name)
    print("تخطٍّ: %d" % len(SKIPS))
    for name in SKIPS:
        print("  - %s" % name)
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
