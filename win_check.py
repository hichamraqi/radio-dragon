# -*- coding: utf-8 -*-
"""فحص ما لا يمكن فحصه إلا على ويندوز: جلسة الصوت الحقيقية، ومنطق التحكم، والزر.

يُشغَّل على GitHub Actions (windows-latest) قبل أي إصدار، ويُشغَّل عند الحاجة
بأمر واحد على جهاز المستخدم:  python win_check.py

النتيجة تُطبع بالعربية والإنجليزية، وتُخرج رمز 1 عند أي فشل حقيقي.
"""

import json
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
# هل في هذا الجهاز مخرج صوت؟ يُقاس في عملية منفصلة، لأن pycaw على جهاز بلا
# مخرج صوت ينهي العملية بـ 0xC0000409، وهو انهيار أصلي لا يلتقطه try/except.
HAS_AUDIO = True
HIGHLIGHTS = []
PYCAW_VERSION = ""


def probe_pycaw_version():
    """إصدار pycaw الحقيقي قبل أن تضع الفحوص نسخاً مزيّفة في sys.modules."""
    global PYCAW_VERSION
    try:
        import pycaw  # noqa: F401
    except Exception:
        PYCAW_VERSION = ""
        return
    try:
        from importlib.metadata import version as package_version

        PYCAW_VERSION = package_version("pycaw")
    except Exception:
        PYCAW_VERSION = "مثبتة"


def report_path():
    """ملف التقرير الكامل: بجانب win_check.py نفسه، ويُكتب من جديد كل مرة.

    المسار يُحسب من مجلد الملف لا من مجلد التشغيل، فيعمل مهما كان المكان الذي
    شُغّل منه الأمر، ويجد المستخدم التقرير في نفس مجلد البرنامج.
    """
    folder = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(folder, "win-check-report.txt")


class _FileOnly(object):
    """كل ما يُطبع يذهب إلى ملف التقرير، لا إلى الشاشة.

    المستخدم لا يريد نسخ نص من نافذة سوداء، فيقرأ هو سطراً أو سطرين، ويُرسل
    الملف كاملاً. ولو انقطع الفحص في المنتصف، فما كُتب محفوظ لأنه يُفرَّغ فوراً.
    """

    def __init__(self, handle):
        self.handle = handle

    def write(self, data):
        try:
            self.handle.write(data)
            self.handle.flush()
        except Exception:
            pass

    def flush(self):
        try:
            self.handle.flush()
        except Exception:
            pass

    def isatty(self):
        return False


def audio_endpoint_count():
    """عدد مخارج الصوت، مقيساً في عملية منفصلة.

    السيرفر الذي يشغّل الفحص قد لا يملك جهاز صوت، وpycaw هناك يقتل العملية
    بانهيار أصلي (0xC0000409) قبل أن يُكتب الحكم. نقيس في طفل: إن انهار أو
    أعاد صفراً، نسجّل تخطياً صريحاً ونكمل بقية الفحوص بدل أن نموت بلا نتيجة.
    """
    code = (
        "import json\n"
        "try:\n"
        "    from pycaw.pycaw import AudioUtilities\n"
        "    print(json.dumps({'n': len(AudioUtilities.GetAllDevices())}))\n"
        "except Exception as exc:\n"
        "    print(json.dumps({'n': 0, 'err': str(exc)}))\n"
    )
    try:
        import subprocess

        out = subprocess.run([sys.executable, "-c", code], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=90)
        text = (out.stdout or b"").decode("utf-8", "replace").strip().splitlines()
        if out.returncode == 0 and text:
            return int(json.loads(text[-1]).get("n") or 0)
    except Exception:
        pass
    return 0


def run_section_in_child(section, timeout=240):
    """يشغّل قسماً كاملاً في عملية طفل، ويقرأ تقريره.

    pycaw على سيرفر بلا محرّك صوت حقيقي ينهي العملية بانهيار أصلي (0xC0000409)
    لا يلتقطه try/except. فنجعل القسم الذي يلمس الصوت يعيش في طفل: إن انهار
    نسجّل تخطياً صريحاً ونكمل، ويبقى الحكم مكتوباً. الفحص الحقيقي للصوت يبقى
    على جهاز المستخدم حيث يوجد مخرج صوت فعلي.
    """
    import subprocess

    child_report = os.path.join(tempfile.gettempdir(), "win-check-child-%s.txt" % section)
    try:
        os.remove(child_report)
    except OSError:
        pass
    try:
        run = subprocess.run(
            [sys.executable, os.path.abspath(__file__), "--section", section,
             "--child-report", child_report],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout)
        code = run.returncode
    except Exception as exc:
        skip("قسم %s في عملية فرعية" % section, "تعذر تشغيله: %s" % exc)
        return False
    lines = []
    try:
        with open(child_report, encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
    except Exception:
        lines = []
    for line in lines:
        if line.startswith("PASS  ") or line.startswith("FAIL  ") or line.startswith("SKIP  "):
            print(line, flush=True)
            name = line[6:].split("  ")[0]
            if line.startswith("FAIL  "):
                FAILURES.append(name)
            elif line.startswith("SKIP  "):
                SKIPS.append(name)
    if code == 0:
        return True
    skip("قسم %s في عملية فرعية" % section,
         "انهار الطفل برمز %d بعد %d سطراً (محرّك الصوت على هذا السيرفر غير صالح للفحص)"
         % (code, len(lines)))
    return False


def head(text):
    print("\n=== %s ===" % text, flush=True)


def ok(name, detail=""):
    print("PASS  %s%s" % (name, ("  " + detail) if detail else ""), flush=True)
    if any(word in name for word in ("ضبط", "جلسة", "جهاز", "القراءة")):
        HIGHLIGHTS.append("PASS  %s%s" % (name, ("  " + detail) if detail else ""))


def fail(name, detail=""):
    print("FAIL  %s%s" % (name, ("  " + detail) if detail else ""), flush=True)
    FAILURES.append(name)
    HIGHLIGHTS.append("FAIL  %s%s" % (name, ("  " + detail) if detail else ""))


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
    for name in ("pycaw", "comtypes", "psutil", "miniaudio"):
        try:
            mod = __import__(name)
            print("%s: %s" % (name, getattr(mod, "__version__", "?")))
        except Exception as exc:
            print("%s: غير متاح (%s)" % (name, exc))
    try:
        from PyQt5.QtCore import PYQT_VERSION_STR, QT_VERSION_STR

        print("PyQt5: %s (Qt %s)" % (PYQT_VERSION_STR, QT_VERSION_STR))
    except Exception as exc:
        print("PyQt5: غير متاح (%s)" % exc)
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
    drop_fakes()
    import importlib

    import miniaudio

    volume_mod = importlib.import_module("volume")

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


# ---------------------------------------------------------------- مستوى الأجهزة

def device_logic_tests():
    head("مستوى الأجهزة: المنطق (pycaw مزيّف)")
    real_platform = sys.platform

    class WinPlatform(str):
        def startswith(self, prefix, *args):
            if prefix == "win":
                return True
            return real_platform.startswith(prefix, *args)

    sys.platform = WinPlatform("win32")
    try:
        _device_logic_body()
    finally:
        sys.platform = real_platform


def _device_logic_body():
    import importlib
    import types

    class Endpoint:
        def __init__(self, level=0.5, ignore=False):
            self.level = level
            self.mute = False
            self.ignore = ignore

        def GetMasterVolumeLevelScalar(self):
            return self.level

        def SetMasterVolumeLevelScalar(self, value, ctx):
            if not self.ignore:
                self.level = value

        def GetMute(self):
            return self.mute

        def SetMute(self, flag, ctx):
            self.mute = flag

    class Dev:
        def __init__(self, ident, name, endpoint, state=1):
            self.id = ident
            self.FriendlyName = name
            self.EndpointVolume = endpoint
            self.state = state

    class Utilities:
        devices = []

        @classmethod
        def GetAllDevices(cls, data_flow=None):
            return list(cls.devices)

    def install(devices):
        Utilities.devices = list(devices)
        pkg = types.ModuleType("pycaw")
        pkg.__version__ = "fake"
        inner = types.ModuleType("pycaw.pycaw")
        inner.AudioUtilities = Utilities
        sys.modules["pycaw"] = pkg
        sys.modules["pycaw.pycaw"] = inner
        sys.modules.pop("devicevolume", None)
        return importlib.import_module("devicevolume")

    headphones = Endpoint(0.5)
    speakers = Endpoint(0.9)
    fake_mic = Endpoint(0.3)
    mod = install([
        Dev("dev-a", "سماعات", headphones),
        Dev("dev-b", "مكبر الصوت", speakers),
        Dev("dev-mic", "ميكروفون", fake_mic, state=2),
    ])
    control = mod.DeviceVolume(log=lambda m: None)

    found = control.devices()
    names = [name for _ident, name in found]
    (ok if ("سماعات" in names and "مكبر الصوت" in names and "ميكروفون" not in names) else fail)(
        "قراءة أجهزة الإخراج النشطة", str(names))

    (ok if control.get_level("dev-a") == 50 else fail)("قراءة مستوى جهاز", str(control.get_level("dev-a")))

    success, actual, reason = control.set_level("dev-a", 35)
    (ok if (success and abs(headphones.level - 0.35) < 0.01 and actual == 35) else fail)(
        "ضبط مستوى جهاز وقراءته مرتجعة", "level=%.2f actual=%s" % (headphones.level, actual))

    muted = Endpoint(0.7)
    muted.mute = True
    install([Dev("dev-c", "سماعات ثانية", muted)])
    control = mod.DeviceVolume(log=lambda m: None)
    control.set_level("dev-c", 60)
    (ok if not muted.mute else fail)("رفع كتم الجهاز عند الضبط")

    deaf = Endpoint(1.0, ignore=True)
    install([Dev("dev-d", "جهاز لا يستجيب", deaf)])
    control = mod.DeviceVolume(log=lambda m: None)
    success, actual, reason = control.set_level("dev-d", 20)
    (ok if (not success and "القراءة بعد الضبط" in reason) else fail)(
        "ضبط بلا أثر على جهاز يُكتشف", reason)

    install([])
    control = mod.DeviceVolume(log=lambda m: None)
    (ok if control.devices() == [] else fail)("لا أجهزة: قائمة فارغة بلا استثناء")

    # الجهاز المعطّل يظهر معلَّماً لا مخفياً (Voicemeeter عنده معطّل)
    install([
        Dev("dev-on", "مكبر الصوت", Endpoint(0.8), state=1),
        Dev("dev-off", "Voicemeeter Input", Endpoint(0.5), state=2),
        Dev("dev-gone", "CABLE In 16ch", Endpoint(0.7), state=4),
    ])
    control = mod.DeviceVolume(log=lambda m: None)
    listed = control.render_endpoints()
    names = {name: state for _ident, name, state in listed}
    (ok if names.get("Voicemeeter Input") == "معطّل" else fail)(
        "الجهاز المعطّل يظهر معلَّماً", str(names))
    (ok if names.get("CABLE In 16ch") == "غير موصول" else fail)(
        "الجهاز غير الموصول يظهر بحالته", str(names))
    (ok if len(control.devices()) == 1 else fail)(
        "قائمة التشغيل تبقى للنشط وحده", str(control.devices()))


def drop_fakes():
    """الفحوص المزيّفة تترك pycaw مزيّفاً في sys.modules.

    هذا بالضبط ما جعل الفحص الحقيقي يقول «أجهزة إخراج نشطة: 0» بينما التطبيق
    يرى 5: كان الفحص الحقيقي يستخدم الوحدة المستوردة مع pycaw المزيّفة.
    """
    fake = sys.modules.get("pycaw")
    if fake is None or str(getattr(fake, "__version__", "")) != "fake":
        return
    for name in [n for n in list(sys.modules) if n == "pycaw" or n.startswith("pycaw.")]:
        sys.modules.pop(name, None)
    for name in ("volume", "devicevolume"):
        sys.modules.pop(name, None)


def real_device_roundtrip(devicevolume_mod):
    head("مستوى الأجهزة: أجهزة حقيقية، ضبط وقراءة مرتجعة")
    drop_fakes()
    import importlib

    devicevolume_mod = importlib.import_module("devicevolume")
    control = devicevolume_mod.DeviceVolume(log=lambda m: None)
    if not control.available:
        skip("دورة مستوى الأجهزة", control.reason)
        return
    devices = control.devices()
    print("أجهزة إخراج مقروءة: %s | نشطة: %d"
          % (getattr(control, "last_raw_count", "؟"), len(devices)))
    for ident, name in devices:
        print("   - %s" % name)
    if not devices:
        # جهاز بلا نقطة إخراج (مثل مشغّل CI) لا يستطيع اختبار الضبط الحقيقي،
        # وهذا تخطٍّ صريح لا فشل: المنطق نفسه مُختبَر فوق pycaw مزيّف.
        skip("دورة مستوى الأجهزة", "لا جهاز إخراج نشط: %s" % (control.reason or "بلا سبب"))
        return
        return
    for ident, name in devices[:2]:
        original = control.get_level(ident)
        bad = []
        for target in (80, 50, 20):
            success, actual, reason = control.set_level(ident, target)
            line = "%s: طلب %d%% -> %s%%" % (name, target, actual)
            if success and actual is not None and abs(actual - target) <= 2:
                ok("ضبط جهاز %s" % name, line)
            else:
                bad.append(line + " " + reason)
                fail("ضبط جهاز %s" % name, line + "  " + reason)
        if original is not None:
            success, actual, reason = control.set_level(ident, original)
            (ok if success else fail)(
                "إعادة جهاز %s إلى مستواه" % name, "%d%%" % original)
        if bad:
            print("اختلافات: %s" % "; ".join(bad))


# ---------------------------------------------------------------- الواجهة والزر

def ui_tests():
    head("الواجهة: الزر والمنزلق")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt5.QtWidgets import QApplication
    import radio_dragon

    radio_dragon.install_qt_message_filter()

    app = QApplication.instance() or QApplication([])
    window = radio_dragon.RadioWindow()

    class FakeEngine:
        def __init__(self):
            self.station = None
            self.prebuffer = 5
            self.device_name = ""
            self.reconnects = 0
            self.rebuilds = 0
            self.alternates = []
            self.playing_flag = False

        def playing(self):
            return self.playing_flag

        def play(self, station, alternates=None):
            self.station = station
            self.alternates = list(alternates or [])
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
            self.import_ok = True
            self.last_result = ""
            self.last_attempt = {}
            self.session_level = 100
            self.muted = False
            self.session_pid = os.getpid()
            self.session_device = "جهاز تجريبي"
            self.device_hint = ""
            self._session_id = "fake-session"
            self._AudioUtilities = object()

        def scan(self):
            return []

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

    class FakeSetter:
        def __init__(self):
            self.posts = []
            self.stopped = False

        def post(self, value):
            self.posts.append(value)

        def stop(self):
            self.stopped = True

    # إشارة من خيط بعد حذف الجسر: كانت تُسقط الخيط بـ RuntimeError في سجل
    # تشغيل ويندوز (wrapped C/C++ object of type Bridge has been deleted).
    class DeletedBridge:
        def __getattr__(self, name):
            raise RuntimeError("wrapped C/C++ object of type Bridge has been deleted")

    setter = radio_dragon.VolumeSetter(DeletedBridge(), lambda message: None)
    try:
        setter._emit("volume_ready", True, "", "")
        radio_dragon.emit_bridge_safely(DeletedBridge(), "status", "نص")
        (ok if setter._halt else fail)("إشارة بعد حذف الجسر لا تُسقط الخيط",
                                       "halt=%s" % setter._halt)
    except Exception as exc:
        fail("إشارة بعد حذف الجسر لا تُسقط الخيط", repr(exc))

    window.engine = FakeEngine()
    window.volume = FakeVolume()
    window.volume_setter = FakeSetter()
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

    # الجودة: اختيار المستخدم يحدد نسخة المحطة، والروابط البديلة تصل للمحرك
    window.cfg["quality"] = 64
    window.stations = [
        {"name": "Radio Dragon 128k", "url_resolved": "http://q/128", "bitrate": 128,
         "codec": "mp3", "countrycode": "MA"},
        {"name": "Radio Dragon 64k", "url_resolved": "http://q/64", "bitrate": 64,
         "codec": "mp3", "countrycode": "MA"},
        {"name": "Radio Dragon 32k", "url_resolved": "http://q/32", "bitrate": 32,
         "codec": "mp3", "countrycode": "MA"},
    ]
    window.list.clear()
    for item_station in window.stations:
        window.list.addItem(window._item_for(item_station))
    window.list.setCurrentRow(0)
    window.play_selected()
    picked = getattr(window.engine, "station", {}) or {}
    if picked.get("url_resolved") == "http://q/64":
        ok("الجودة المختارة تحدد نسخة المحطة", picked.get("url_resolved"))
    else:
        fail("الجودة المختارة تحدد نسخة المحطة", str(picked.get("url_resolved")))
    alts = getattr(window.engine, "alternates", [])
    if alts and "http://q/128" in alts and "http://q/64" not in alts:
        ok("الروابط البديلة تصل للمحرك", str(alts))
    else:
        fail("الروابط البديلة تصل للمحرك", str(alts))
    window.cfg["quality"] = 0
    window.toggle_playback()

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

    if window.volume_setter.posts and 45 in window.volume_setter.posts:
        ok("المنزلق يمرّر القيمة إلى خيط الضبط", str(window.volume_setter.posts[-3:]))
    else:
        fail("المنزلق يمرّر القيمة إلى خيط الضبط", str(window.volume_setter.posts))

    # لا بث: تنبيه عربي لا سجل عطل (كان يُسجَّل عطلاً وهو ليس عطلاً)
    class IdleVolume(FakeVolume):
        def set(self, value):
            self.level = value
            self.reason = "لم أجد جلسة صوت للبرنامج (33 جلسة على 16 جهاز)"
            return False

    window.engine.playing_flag = False
    window.volume = IdleVolume()
    window._volume_warned = False
    window._last_volume_error = ""
    idle_spoken = []
    window.bridge.announce.connect(idle_spoken.append)
    window.volume_slider.setValue(60)
    window._on_volume_result(False, -1, "لم أجد جلسة صوت للبرنامج (33 جلسة على 16 جهاز)")
    status = window.status.toPlainText()
    (ok if "شغّل محطة الأول" in status else fail)("لا بث: التنبيه بالعربية", status[:60])
    (ok if not window._last_volume_error else fail)(
        "لا بث: لا يُسجَّل كعطل", window._last_volume_error[:60])
    (ok if any("شغّل محطة الأول" in line for line in idle_spoken) else fail)(
        "لا بث: يُنطق مرة واحدة", str(idle_spoken[-1:])[:80])
    window.engine.playing_flag = True

    # ---- السقوط إلى مستوى الجهاز عندما لا جلسة للبرنامج ----
    class FallbackVolume(FakeVolume):
        def __init__(self):
            FakeVolume.__init__(self)
            self.device_fallback = True
            self.device_fallback_name = "سماعات"
            self.session_level = 40

    window.volume = FallbackVolume()
    window._device_fallback_spoken = False
    fallback_spoken = []
    window.bridge.announce.connect(fallback_spoken.append)
    window._on_volume_result(True, 40, "")
    window._on_volume_result(True, 40, "")
    said = [line for line in fallback_spoken if "مستوى الجهاز" in line]
    (ok if len(said) == 1 else fail)("السقوط إلى مستوى الجهاز يُنطق مرة واحدة", str(len(said)))
    (ok if said and "سماعات" in said[0] else fail)(
        "النطق يسمّي الجهاز", said[0][:70] if said else "لا شيء")

    import volume as volume_mod_local
    control = volume_mod_local.VolumeControl(log=lambda m: None)
    try:
        result = control._device_fallback(0.5, True)
        (ok if result in (True, False) else fail)(
            "السقوط إلى مستوى الجهاز لا يرفع استثناءً", str(result))
    except Exception as exc:
        fail("السقوط إلى مستوى الجهاز لا يرفع استثناءً", repr(exc))

    # ---- السقوط إلى مستوى الجهاز لا يلمس إلا جهاز التشغيل ----
    control = volume_mod_local.VolumeControl(log=lambda m: None)
    devices = [
        ("id-cable", "CABLE In 16ch (VB-Audio Virtual Cable)"),
        ("id-realtek", "Casque (Realtek(R) Audio)"),
    ]
    chosen, why = control._match_opened_device(devices)
    (ok if chosen is None else fail)(
        "بلا جهاز مفتوح: يمتنع ولا يختار أول جهاز", str(chosen))
    control.set_opened_device("Casque (Realtek(R) Audio)", "")
    chosen, why = control._match_opened_device(devices)
    (ok if (chosen and chosen[0] == "id-realtek") else fail)(
        "يختار جهاز التشغيل لا أول جهاز في القائمة", str(chosen))
    control.set_opened_device("اسم آخر تماماً", "id-realtek")
    chosen, why = control._match_opened_device(devices)
    (ok if (chosen and chosen[0] == "id-realtek") else fail)("المطابقة بالمعرّف تسبق الاسم", str(chosen))
    control.set_opened_device("Voicemeeter Input", "")
    chosen, why = control._match_opened_device(devices)
    (ok if chosen is None else fail)("جهاز غير موجود: يمتنع", why)
    control.set_opened_device("CABLE In 16ch", "")
    chosen, why = control._match_opened_device(devices)
    (ok if (chosen and chosen[0] == "id-cable") else fail)("اسم جزئي وحيد: يقبله", str(chosen))
    control.set_opened_device("CABLE In 16ch", "")
    twin = devices + [("id-cable2", "CABLE In 16ch (VB-Audio Virtual Cable) 2")]
    chosen, why = control._match_opened_device(twin)
    (ok if chosen is None else fail)("اسم مكرر: يمتنع بدل التخمين", str(chosen))

    class TinyBackend:
        def __init__(self, ids):
            self.ids = ids

        def devices(self):
            return [(i, i) for i in self.ids]

    good, why_good = control._verify_device_identity(
        TinyBackend(["id-cable"]), ("id-cable", "CABLE In 16ch"))
    (ok if good else fail)("التحقق من الهوية قبل الكتابة", why_good)
    bad, why_bad = control._verify_device_identity(
        TinyBackend(["id-other"]), ("id-cable", "CABLE In 16ch"))
    (ok if not bad else fail)("جهاز زال بين القراءة والكتابة: يمتنع", why_bad)

    # لا كتابة على أي جهاز عندما لا نعرف جهاز التشغيل
    class RecordingBackend:
        available = True
        reason = ""

        def __init__(self):
            self.writes = []

        def devices(self):
            return [("id-cable", "CABLE In 16ch"), ("id-realtek", "Casque")]

        def set_level(self, ident, percent):
            self.writes.append((ident, percent))
            return True, percent, ""

    backend_probe = RecordingBackend()
    control = volume_mod_local.VolumeControl(log=lambda m: None)
    result = control._device_fallback(0.35, True)
    (ok if result is False else fail)("بلا جهاز مفتوح: لا كتابة إطلاقاً", str(result))

    # ---- لقطة المحطات من المستودع ----
    (ok if radio_dragon.snapshot_url("MA").endswith("/stations/MA.json") else fail)(
        "عنوان لقطة الدولة", radio_dragon.snapshot_url("MA"))
    sample = [{"name": "من اللقطة", "url_resolved": "http://x/s1.mp3", "codec": "mp3"}]
    real_snap = radio_dragon.fetch_snapshot_stations
    real_api = radio_dragon.api_get
    try:
        radio_dragon.fetch_snapshot_stations = lambda code: [radio_dragon.normalize_station(x) for x in sample]

        def boom(*a, **k):
            raise AssertionError("يجب ألا يُسأل الدليل إن نجحت اللقطة")

        radio_dragon.api_get = boom
        got = radio_dragon.fetch_stations("MA")
        (ok if got and got[0]["name"] == "من اللقطة" else fail)(
            "اللقطة أولاً ولا يُسأل الدليل", str([g["name"] for g in got]))

        def no_snap(code):
            raise IOError("لا لقطة")

        radio_dragon.fetch_snapshot_stations = no_snap
        radio_dragon.api_get = lambda path, params=None, **k: [
            {"name": "من الدليل", "url_resolved": "http://x/s2.mp3", "codec": "mp3"}]
        got = radio_dragon.fetch_stations("MA")
        (ok if got and got[0]["name"] == "من الدليل" else fail)(
            "بلا لقطة: الدليل بديلاً", str([g["name"] for g in got]))

        radio_dragon.fetch_snapshot_stations = real_snap
        real_index = radio_dragon.fetch_snapshot_json
        radio_dragon.fetch_snapshot_json = lambda name, timeout=None: {
            "countries": {"MA": {"count": 58, "name": "Morocco"}}}
        countries = radio_dragon.fetch_snapshot_countries()
        radio_dragon.fetch_snapshot_json = real_index
        (ok if countries and countries[0]["code"] == "MA" and countries[0]["count"] == 58 else fail)(
            "فهرس الدول من اللقطة", str(countries[:1]))
    finally:
        radio_dragon.fetch_snapshot_stations = real_snap
        radio_dragon.api_get = real_api

    # ---- الصوت: ينتظر جهاز التشغيل ولا يرفض ولا يلمس غيره ----
    import sys as sys_mod
    import types as types_mod
    import volume as volume_mod_wait

    class WaitingBackend:
        available = True
        reason = ""

        def __init__(self):
            self.writes = []

        def devices(self):
            return [("id-cable", "CABLE In 16ch"), ("id-realtek", "Casque (Realtek(R) Audio)")]

        def set_level(self, ident, percent):
            self.writes.append((ident, percent))
            return True, percent, ""

    wait_backend = WaitingBackend()
    fake_mod = types_mod.ModuleType("devicevolume")
    fake_mod.DeviceVolume = lambda log=None: wait_backend
    real_devmod = sys_mod.modules.get("devicevolume")
    sys_mod.modules["devicevolume"] = fake_mod
    try:
        waiting = volume_mod_wait.VolumeControl(log=lambda m: None)
        result = waiting._device_fallback(0.9, True)
        (ok if result is False and getattr(waiting, "deferred", False) else fail)(
            "بلا جهاز: ينتظر لا يرفض",
            "deferred=%s reason=%s" % (getattr(waiting, "deferred", None), waiting.reason))
        (ok if waiting.reason == volume_mod_wait.VOLUME_WAITING else fail)(
            "سبب الانتظار معروف للواجهة", waiting.reason)
        (ok if not wait_backend.writes else fail)(
            "أثناء الانتظار: لا كتابة على أي جهاز", str(wait_backend.writes))
        # ثم يصل الجهاز: يُضبط هو بالتحديد
        waiting.set_opened_device("Casque (Realtek(R) Audio)", "id-realtek")
        result = waiting._device_fallback(0.9, True)
        (ok if result is True and wait_backend.writes == [("id-realtek", 90)] else fail)(
            "بعد وصول الجهاز: يُضبط هو لا غيره", str(wait_backend.writes))
    finally:
        if real_devmod is None:
            sys_mod.modules.pop("devicevolume", None)
        else:
            sys_mod.modules["devicevolume"] = real_devmod

    class OpenedVolume:
        device_fallback = False
        device_fallback_name = ""
        session_level = 95
        level = 95
        reason = ""

        def describe(self):
            return "ok"

    window.engine.playing_flag = True
    window.volume = OpenedVolume()
    window._volume_wait_started = 0.0
    window._volume_attempt = 0
    failed_before = getattr(window, "_volume_problem", "")
    window._on_volume_result(False, -1, volume_mod_wait.VOLUME_WAITING)
    (ok if window._volume_wait_started > 0 else fail)(
        "الواجهة تبدأ عدّاد الانتظار", "%.1f" % window._volume_wait_started)
    (ok if getattr(window, "_volume_problem", "") == failed_before else fail)(
        "الانتظار ليس عطلاً مسجلاً", str(window._volume_problem))

    setter = radio_dragon.VolumeSetter(window.bridge, lambda m: None)
    setter.set_opened_device("Casque (Realtek(R) Audio)", "id-realtek")
    (ok if setter._opened[0] == "Casque (Realtek(R) Audio)" and setter._opened[1] == "id-realtek" else fail)(
        "خيط الضبط يستلم جهاز التشغيل", str(setter._opened))

    # ---- قائمة المحطات: المرايا والمهلة والكاش ----
    hosts = [m.split("//")[-1] for m in radio_dragon.MIRRORS]
    (ok if not any("at1" in h or "nl1" in h for h in hosts) else fail)(
        "لا مرايا ميتة في القائمة", str(hosts))
    (ok if radio_dragon.API_TIMEOUT <= 6 else fail)(
        "المهلة ست ثوانٍ أو أقل", str(radio_dragon.API_TIMEOUT))
    (ok if radio_dragon.API_ATTEMPTS == 1 else fail)(
        "محاولة واحدة لكل مرآة", str(radio_dragon.API_ATTEMPTS))

    import urllib.request as _ur
    real_urlopen = _ur.urlopen
    asked = []

    class FakeResp:
        def __init__(self, payload):
            self.payload = payload

        def read(self):
            return self.payload

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=None):
        url = getattr(req, "full_url", str(req))
        asked.append((url, timeout))
        if "de1" in url:
            time.sleep(0.5)
            raise OSError("timeout")
        return FakeResp(b'[{"name":"\u0645\u062d\u0637\u0629","url_resolved":"http://x/1","codec":"mp3"}]')

    started = time.perf_counter()
    try:
        _ur.urlopen = fake_urlopen
        data = radio_dragon.api_get("/json/stations/search", {"countrycode": "MA"})
        elapsed = time.perf_counter() - started
    finally:
        _ur.urlopen = real_urlopen
    (ok if data and data[0]["name"] == "محطة" else fail)("api_get يعيد أول نجاح", str(data)[:40])
    (ok if len(asked) >= 1 else fail)("سُئلت مرآة واحدة على الأقل", str(len(asked)))
    (ok if elapsed < 2.0 else fail)("مرآة بطيئة لا تحجب الحيّة", "%.2f ث" % elapsed)

    window.list.clear()
    window.stations = []
    fake_cache = [radio_dragon.normalize_station(
        {"name": "محطة محفوظة", "url_resolved": "http://x/2", "codec": "mp3"})]
    real_loader = radio_dragon.load_cached_stations
    spoken_cache = []
    window.bridge.announce.connect(spoken_cache.append)
    try:
        radio_dragon.load_cached_stations = lambda code: list(fake_cache)
        window._on_stations("country", [], "The read operation timed out")
    finally:
        radio_dragon.load_cached_stations = real_loader
    (ok if window.list.count() == 1 else fail)("فشل التحديث: القائمة المحفوظة تُعرض",
                                               str(window.list.count()))
    (ok if any("محفوظة" in line for line in spoken_cache) else fail)(
        "فشل التحديث: يُقال بالعربية", str(spoken_cache[-1:])[:80])

    floor = min(value for value, _label in radio_dragon.RadioWindow.QUALITY_OPTIONS if value)
    (ok if floor == 8 else fail)("أقل جودة معروضة 8 كيلوبت", str(floor))
    (ok if max(value for value, _l in radio_dragon.RadioWindow.QUALITY_OPTIONS) == 128 else fail)(
        "أعلى جودة معروضة 128 كيلوبت", "ok")

    report = window.volume.describe()
    (ok if report else fail)("تشخيص الصوت يعمل", report[:40])

    # ---- نافذة مستوى الأجهزة ----
    class FakeDeviceBackend:
        available = True
        reason = ""

        def __init__(self):
            self.levels = {"dev-a": 70, "dev-b": 40}
            self.calls = []

        def devices(self):
            return [("dev-a", "سماعات"), ("dev-b", "مكبر الصوت")]

        def get_level(self, ident):
            return self.levels.get(ident)

        def set_level(self, ident, percent):
            self.calls.append((ident, percent))
            self.levels[ident] = percent
            return True, percent, ""

    backend = FakeDeviceBackend()
    spoken = []
    dialog = radio_dragon.DeviceVolumeDialog(None, backend, [], spoken.append)
    (ok if len(dialog.rows) == 2 else fail)("النافذة تبدأ بسطرين", "%d سطر" % len(dialog.rows))
    first = dialog.rows[0]
    names = [first.combo.itemText(i) for i in range(first.combo.count())]
    (ok if names == ["سماعات", "مكبر الصوت"] else fail)("قائمة الأجهزة في السطر", str(names))
    (ok if first.combo.accessibleName() == "جهاز السطر 1" else fail)(
        "اسم مربع الاختيار لـ NVDA", first.combo.accessibleName())
    (ok if first.slider.accessibleName() == "مستوى السطر 1" else fail)(
        "اسم مزلق السطر لـ NVDA", first.slider.accessibleName())
    (ok if first.slider.value() == backend.levels[first.device_id()] else fail)(
        "السطر يقرأ مستوى جهازه عند الفتح", "%d%%" % first.slider.value())
    before = backend.levels[first.device_id()]
    first.slider.setValue(25)
    applied = backend.levels[first.device_id()]
    (ok if applied == 25 else fail)("تغيير المزلق يُطبَّق فوراً بلا زر حفظ", "%d%% -> %d%%" % (before, applied))
    (ok if "25" in first.slider.accessibleDescription() else fail)(
        "وصف المزلق يعلن المستوى الجديد", first.slider.accessibleDescription())
    second_device = dialog.rows[1].device_id()
    (ok if second_device != first.device_id() else fail)(
        "السطر الثاني يبدأ بجهاز آخر", "%s / %s" % (first.device_id(), second_device))
    grew = dialog.add_row()
    (ok if (grew and len(dialog.rows) == 3) else fail)("إضافة سطر", "%d سطر" % len(dialog.rows))
    dialog.remove_row()
    (ok if len(dialog.rows) == 2 else fail)("حذف سطر", "%d سطر" % len(dialog.rows))
    levels = dialog.levels()
    (ok if (len(levels) == 2 and all("id" in item and "level" in item for item in levels)) else fail)(
        "حفظ الأسطر عند الإغلاق", str(levels))
    errors = [line for line in spoken if "تعذر" in line]
    (ok if not errors else fail)("لا إعلانات فشل عند ضبط ناجح", str(errors))
    dialog.close()

    window.engine.stop()
    window.close()
    app.processEvents()



# ---------------------------------------------------------------- السيناريو الذي وقع: pycaw غائبة

class FakeComError(Exception):
    """مثل comtypes.COMError: كود ويندوز في hresult وفي أول وسيط."""

    def __init__(self, hresult, text="فشل من ويندوز"):
        super().__init__(hresult, text, None)
        self.hresult = hresult
        self.text = text


def _win_platform():
    real_platform = sys.platform

    class WinPlatform(str):
        def startswith(self, prefix, *args):
            if prefix == "win":
                return True
            return real_platform.startswith(prefix, *args)

    return WinPlatform("win32"), real_platform


def missing_pycaw_tests():
    """نفس ما وقع على جهاز المستخدم: لا pycaw، فيجب أن يُعلن السبب لا أن يصمت."""
    head("pycaw غائبة: الإعلان لا الصمت")
    import importlib

    saved = {name: sys.modules.pop(name) for name in list(sys.modules)
             if name == "pycaw" or name.startswith("pycaw.")}

    class Blocker:
        def find_spec(self, name, path=None, target=None):
            if name == "pycaw" or name.startswith("pycaw."):
                raise ImportError("No module named 'pycaw'")
            return None

    blocker = Blocker()
    platform_value, real_platform = _win_platform()
    sys.platform = platform_value
    sys.meta_path.insert(0, blocker)
    for name in ("volume", "devicevolume"):
        sys.modules.pop(name, None)
    try:
        volume = importlib.import_module("volume")
        control = volume.VolumeControl(log=lambda m: None)
        (ok if not control.import_ok else fail)("pycaw غائبة: import_ok = False")
        (ok if "pycaw" in control.reason else fail)("pycaw غائبة: السبب يذكرها", control.reason)
        (ok if control.set(50) is False else fail)("pycaw غائبة: set يعيد False بلا استثناء")
        described = control.describe()
        (ok if "pycaw" in described else fail)("pycaw غائبة: التقرير المنطوق يذكرها", described[:90])
        text = volume.diagnostics_text(control, None, "فحص")
        (ok if "pycaw: غير مثبتة" in text else fail)("التشخيص يقول إن pycaw غير مثبتة")
        (ok if sys.executable in text else fail)("التشخيص يذكر مسار المفسّر")
        (ok if str(os.getpid()) in text else fail)("التشخيص يذكر معرّف العملية")
        dv = importlib.import_module("devicevolume").DeviceVolume(log=lambda m: None)
        (ok if (not dv.available and "pycaw" in dv.reason) else fail)(
            "مستوى الأجهزة: غير متاح وسببه مذكور", dv.reason)
    finally:
        sys.platform = real_platform
        sys.meta_path.remove(blocker)
        sys.modules.update(saved)
        for name in ("volume", "devicevolume"):
            sys.modules.pop(name, None)


# ---------------------------------------------------------------- حالات تُفشل الضبط عادةً

def _install_fakes(module_name, default_sessions, devices):
    """pycaw مزيّف: جلسات الجهاز الافتراضي، وأجهزة لكل منها جلساتها."""
    import importlib
    import types

    class Enumerator:
        def __init__(self, sessions):
            self._sessions = sessions

        def GetCount(self):
            return len(self._sessions)

        def GetSession(self, index):
            return Control2(self._sessions[index])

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
            return self._s.ctl

    class Manager:
        def __init__(self, sessions):
            self._sessions = sessions

        def GetSessionEnumerator(self):
            return Enumerator(self._sessions)

    class Device:
        def __init__(self, ident, name, sessions, state=1, endpoint_error=None):
            self.id = ident
            self.FriendlyName = name
            self.state = state
            self.AudioSessionManager = Manager(sessions)
            self._endpoint_error = endpoint_error

        @property
        def EndpointVolume(self):
            if self._endpoint_error is not None:
                raise self._endpoint_error
            return self

        def GetMasterVolumeLevelScalar(self):
            return 0.5

        def GetMute(self):
            return False

    class Utilities:
        @classmethod
        def GetAllSessions(cls):
            return list(default_sessions)

        @classmethod
        def GetAllDevices(cls, *args, **kwargs):
            return list(devices)

    class Session:
        def __init__(self, ctl, ident="s1", state=1, pid=None):
            self.ctl = ctl
            self.InstanceIdentifier = ident
            self.State = state
            self.ProcessId = os.getpid() if pid is None else pid

        @property
        def SimpleAudioVolume(self):
            return self.ctl

    pkg = types.ModuleType("pycaw")
    pkg.__version__ = "fake"
    inner = types.ModuleType("pycaw.pycaw")
    inner.AudioUtilities = Utilities
    utils = types.ModuleType("pycaw.utils")
    utils.AudioSession = Session
    api = types.ModuleType("pycaw.api")
    policy = types.ModuleType("pycaw.api.audiopolicy")
    policy.IAudioSessionControl2 = object
    for name, mod in (("pycaw", pkg), ("pycaw.pycaw", inner), ("pycaw.utils", utils),
                      ("pycaw.api", api), ("pycaw.api.audiopolicy", policy)):
        sys.modules[name] = mod
    sys.modules.pop(module_name, None)
    return importlib.import_module(module_name), Session, Device


def extra_logic_tests():
    head("حالات تُفشل الضبط: جلسة متأخرة، عملية تابعة، وضع حصري، قراءة مخالفة")
    platform_value, real_platform = _win_platform()
    sys.platform = platform_value
    try:
        _extra_logic_body()
    finally:
        sys.platform = real_platform
        for name in ("volume", "devicevolume"):
            sys.modules.pop(name, None)


def _extra_logic_body():
    import subprocess

    class Ctl:
        def __init__(self, volume=1.0, mute=False, dead=False,
                     ignore_first=False, always_ignore=False, error=None):
            self.volume = volume
            self.mute = mute
            self.dead = dead
            self.ignore_first = ignore_first
            self.always_ignore = always_ignore
            self.error = error

        def GetMasterVolume(self):
            if self.dead:
                raise OSError("dead session")
            return self.volume

        def SetMasterVolume(self, level, ctx):
            if self.error is not None:
                raise self.error
            if self.dead:
                raise OSError("dead session")
            if self.always_ignore:
                return
            if self.ignore_first:
                self.ignore_first = False
                return
            self.volume = level

        def SetMute(self, flag, ctx):
            self.mute = flag

        def GetMute(self):
            return self.mute

    # 1) جلسة تُنشأ بعد بدء البث: ensure ينتظرها
    volume, Session, Device = _install_fakes("volume", [], [])
    control = volume.VolumeControl(log=lambda m: None)
    ctl = Ctl()
    late = Session(ctl, "late")
    state = {"calls": 0}

    class LateUtilities:
        @classmethod
        def GetAllSessions(cls):
            state["calls"] += 1
            return [late] if state["calls"] > 1 else []

        @classmethod
        def GetAllDevices(cls, *args, **kwargs):
            return []

    control._AudioUtilities = LateUtilities
    (ok if control.ensure(2.0) else fail)("جلسة تُنشأ بعد بدء البث: ensure يجدها", control.reason)
    (ok if abs(ctl.volume - control.level / 100.0) < 0.01 else fail)(
        "جلسة متأخرة: المستوى وصل", "volume=%.2f" % ctl.volume)

    # 2) جلسة عملية تابعة
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        child_ctl = Ctl()
        child_session = Session(child_ctl, "child", pid=child.pid)
        volume, Session, Device = _install_fakes("volume", [child_session], [])
        control = volume.VolumeControl(log=lambda m: None)
        (ok if control.available else fail)("جلسة عملية تابعة: عُدّت جلسة البرنامج", control.reason)
        control.set(30)
        (ok if abs(child_ctl.volume - 0.30) < 0.01 else fail)(
            "جلسة عملية تابعة: الضبط وصل", "volume=%.2f" % child_ctl.volume)
    finally:
        child.kill()
        child.wait()

    # 3) جهاز في الوضع الحصري: الكود يُشرح بالعربية
    busy = Ctl(error=FakeComError(0x8889000A))
    session = Session(busy, "busy")
    volume, Session, Device = _install_fakes(
        "volume", [], [Device("dev-x", "سماعة محتكرة", [session],
                              endpoint_error=FakeComError(0x8889000A))])
    control = volume.VolumeControl(log=lambda m: None)
    result = control.set(40)
    (ok if result is False else fail)("الوضع الحصري: الضبط يفشل ولا يُدّعى نجاحه")
    (ok if "الوضع الحصري" in control.reason else fail)(
        "الوضع الحصري: السبب بالعربية", control.reason)

    # 4) قراءة مخالفة مرة واحدة ثم توافق: إعادة المحاولة تنجح
    flaky = Ctl(ignore_first=True)
    volume, Session, Device = _install_fakes("volume", [Session(flaky)], [])
    control = volume.VolumeControl(log=lambda m: None)
    (ok if control.set(55) else fail)("قراءة مخالفة مرة: إعادة المحاولة نجحت", control.reason)
    (ok if abs(flaky.volume - 0.55) < 0.01 else fail)(
        "قراءة مخالفة مرة: المستوى وصل", "volume=%.2f" % flaky.volume)
    (ok if control.write_attempts == 2 else fail)(
        "قراءة مخالفة مرة: المحاولة الثانية هي التي نجحت",
        "write_attempts=%s" % control.write_attempts)

    # 5) جهاز لا يستجيب أبداً: فشل معلن بلا استثناء
    deaf = Ctl(always_ignore=True)
    volume, Session, Device = _install_fakes("volume", [Session(deaf)], [])
    control = volume.VolumeControl(log=lambda m: None)
    result = control.set(70)
    (ok if result is False else fail)("جهاز لا يستجيب: الفشل معلن")
    (ok if "القراءة بعد الضبط" in control.reason else fail)(
        "جهاز لا يستجيب: السبب فيه القراءة", control.reason)
    (ok if control.last_attempt.get("read_back") is not None else fail)(
        "آخر محاولة: القراءة المسجّلة موجودة", str(control.last_attempt))

    # 6) جلسة ميتة تسبق الجلسة الحيّة: يجب تجاوزها لا الاستسلام لها
    stale = Ctl(always_ignore=True)
    good = Ctl()
    volume, Session, Device = _install_fakes(
        "volume", [Session(stale, "stale"), Session(good, "good")], [])
    control = volume.VolumeControl(log=lambda m: None)
    result = control.set(80)
    (ok if result else fail)("جلسة ميتة أولاً: الضبط نجح على الجلسة الحيّة", control.reason)
    (ok if abs(good.volume - 0.80) < 0.01 else fail)(
        "جلسة ميتة أولاً: المستوى وصل للجلسة الحيّة", "good=%.2f" % good.volume)
    (ok if control._session_id == "good" else fail)(
        "جلسة ميتة أولاً: الجلسة المختارة هي الحيّة", control._session_id)

    # 7) قراءة 100% بعد طلب أقل = فشل، لا نجاح
    liar = Ctl(always_ignore=True)
    volume, Session, Device = _install_fakes("volume", [Session(liar, "liar")], [])
    control = volume.VolumeControl(log=lambda m: None)
    result = control.set(20)
    (ok if result is False else fail)("قراءة 100% بعد طلب 20% ليست نجاحاً")
    (ok if "لا تستجيب" in control.reason else fail)(
        "السبب يسمّي الجلسة التي لا تستجيب", control.reason)

    # 8) ملف التشخيص: كل ما طُلب
    volume, Session, Device = _install_fakes(
        "volume", [Session(Ctl(0.8), "diag")], [Device("dev-y", "مكبر الصوت", [])])
    control = volume.VolumeControl(log=lambda m: None)
    control.set(65)
    path = os.path.join(tempfile.gettempdir(), "radio-dragon-volume-diag.txt")
    volume.write_diagnostics(path, control, None, "فحص")
    body = open(path, encoding="utf-8").read()
    checks = [
        ("المفسّر", sys.executable in body),
        ("pycaw", "pycaw:" in body),
        ("الأجهزة", "مكبر الصوت" in body),
        ("الجلسات ومعرّفاتها", "pid=" in body),
        ("آخر محاولة", "آخر محاولة" in body),
        ("القراءة المرتجعة", "قراءة بعدها" in body),
    ]
    for name, present in checks:
        (ok if present else fail)("ملف التشخيص يحتوي %s" % name)
    try:
        os.remove(path)
    except Exception:
        pass


# ---------------------------------------------------------------- التنقل بلوحة المفاتيح

def focus_chain_tests():
    """ضغطة Tab واحدة لكل محطة، في الاتجاهين، وبلا محطة شبح بعد حذف صف."""
    head("التنقل بلوحة المفاتيح: محطة واحدة لكل ضغطة")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt5.QtCore import Qt
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QApplication

    import radio_dragon

    radio_dragon.install_qt_message_filter()
    app = QApplication.instance() or QApplication([])

    def name(widget, dialog):
        if widget is None:
            return "لا شيء"
        for index, row in enumerate(dialog.rows):
            if widget is row.combo:
                return "صف %d مربع" % (index + 1)
            if widget is row.slider:
                return "صف %d مزلق" % (index + 1)
            if widget is row.btn_route:
                return "صف %d شغّل" % (index + 1)
        for label, button in (("إضافة", dialog.btn_add), ("حذف", dialog.btn_remove),
                              ("إغلاق", dialog.btn_close)):
            if widget is button:
                return label
        return type(widget).__name__

    class Backend:
        available = True
        import_ok = True
        reason = ""

        def devices(self):
            return [("dev-a", "سماعات"), ("dev-b", "مكبر الصوت")]

        def get_level(self, ident):
            return 50

        def set_level(self, ident, percent):
            return True, percent, ""

        def describe(self):
            return "ok"

    routed = []
    dialog = radio_dragon.DeviceVolumeDialog(
        None, Backend(), [], lambda text: None, on_route=routed.append)
    dialog.show()
    try:
        app.setActiveWindow(dialog)
    except Exception:
        pass
    app.processEvents()

    rows = dialog.rows
    expected = [rows[0].combo, rows[0].slider, rows[0].btn_route,
                rows[1].combo, rows[1].slider, rows[1].btn_route,
                dialog.btn_add, dialog.btn_remove, dialog.btn_close]
    rows[0].combo.setFocus()
    app.processEvents()

    seen = []
    for _ in range(len(expected)):
        QTest.keyClick(QApplication.focusWidget() or dialog, Qt.Key_Tab)
        app.processEvents()
        seen.append(QApplication.focusWidget())
    # الضغطة الأولى تنتقل من المحطة الأولى إلى التي بعدها، فالمتوقع دورة مُزاحة
    cycle = expected[1:] + expected[:1]
    if seen == cycle:
        ok("Tab للأمام: صف صف بلا محطات زائدة")
    else:
        fail("Tab للأمام: صف صف بلا محطات زائدة",
             " -> ".join(name(item, dialog) for item in seen))

    backwards = []
    for _ in range(len(expected)):
        QTest.keyClick(QApplication.focusWidget() or dialog, Qt.Key_Backtab)
        app.processEvents()
        backwards.append(QApplication.focusWidget())
    if backwards == list(reversed(expected)):
        ok("Shift+Tab للخلف: نفس السلسلة معكوسة")
    else:
        fail("Shift+Tab للخلف: نفس السلسلة معكوسة",
             " -> ".join(name(item, dialog) for item in backwards))

    # حذف صف: لا محطة شبح
    removed = dialog.rows[-1]
    dialog.remove_row()
    app.processEvents()
    chain = dialog.focus_chain()
    ghosts = [item for item in chain if item is removed.combo or item is removed.slider]
    if not ghosts and len(chain) == len(dialog.rows) * 3 + 3:
        ok("حذف صف: السلسلة أُعيد بناؤها بلا شبح", "%d محطة" % len(chain))
    else:
        fail("حذف صف: السلسلة أُعيد بناؤها بلا شبح", "%d محطة" % len(chain))

    # إضافة صف: تدخل السلسلة في مكانها
    before = len(dialog.focus_chain())
    dialog.add_row()
    app.processEvents()
    after = dialog.focus_chain()
    if len(after) == before + 3 and after[-6] is dialog.rows[-1].combo:
        ok("إضافة صف: السلسلة تدخل في مكانها", "%d محطة" % len(after))
    else:
        fail("إضافة صف: السلسلة تدخل في مكانها", "%d محطة" % len(after))
    # زر «شغّل على الجهاز ده» يوجّه الصوت إلى ذلك الجهاز
    dialog.rows[0].btn_route.click()
    app.processEvents()
    (ok if routed and routed[-1] == dialog.rows[0].combo.currentText() else fail)(
        "زر شغّل يوجّه إلى جهاز السطر", str(routed[-1:]))
    dialog.close()

    # النافذة الرئيسية: خمس محطات، واحدة لكل ضغطة
    window = radio_dragon.RadioWindow()
    window.show()
    try:
        app.setActiveWindow(window)
    except Exception:
        pass
    app.processEvents()
    expected_main = window.focus_chain()
    window.list.setFocus()
    app.processEvents()
    main_seen = []
    for _ in range(len(expected_main)):
        QTest.keyClick(QApplication.focusWidget() or window, Qt.Key_Tab)
        app.processEvents()
        main_seen.append(QApplication.focusWidget())
    if main_seen == expected_main[1:] + expected_main[:1]:
        ok("النافذة الرئيسية: Tab واحد لكل محطة", "%d محطة" % len(expected_main))
    else:
        fail("النافذة الرئيسية: Tab واحد لكل محطة",
             " -> ".join(type(item).__name__ if item else "لا شيء" for item in main_seen))
    window.close()
    app.processEvents()


# ---------------------------------------------------------------- عاصفة إعادة البناء

def engine_storm_tests():
    """التقطيع الذي سمعه: إعادة بناء الصوت كل ربع ثانية أثناء التخزين والانتقال."""
    head("عاصفة إعادة البناء: واحدة لكل انقطاع، ولا شيء أثناء التخزين")
    import radio_engine

    def make_engine():
        return radio_engine.RadioEngine(
            log=lambda m: None, on_status=lambda t: None,
            on_now_playing=lambda t: None, on_stats=lambda k, b: None)

    # 1) انقطاع واحد: إعادة بناء واحدة، لا واحدة كل نبضة
    engine = make_engine()
    calls = {"n": 0}

    def fake_rebuild():
        calls["n"] += 1
        engine._decode_alive = True

    engine._rebuild_decoder = fake_rebuild
    engine._device = object()
    engine._starting = False
    engine._decode_alive = False
    worker = threading.Thread(target=engine._monitor, daemon=True)
    worker.start()
    time.sleep(1.2)
    engine._stop_evt.set()
    worker.join(2.0)
    (ok if calls["n"] == 1 else fail)(
        "انقطاع واحد: إعادة بناء واحدة فقط", "%d إعادة في 1.2 ثانية" % calls["n"])

    # 2) أثناء التخزين المؤقت أو الانتقال: لا إعادة بناء أبداً
    engine2 = make_engine()
    calls2 = {"n": 0}
    engine2._rebuild_decoder = lambda: calls2.__setitem__("n", calls2["n"] + 1)
    engine2._device = None
    engine2._starting = True
    engine2._decode_alive = False
    worker2 = threading.Thread(target=engine2._monitor, daemon=True)
    worker2.start()
    time.sleep(0.8)
    engine2._stop_evt.set()
    worker2.join(2.0)
    (ok if calls2["n"] == 0 else fail)(
        "أثناء التخزين المؤقت: لا إعادة بناء", "%d إعادة" % calls2["n"])

    # 3) انقطاع قصير في البيانات لا يقتل المفكوك (كان يقتله فيعيد البناء)
    import miniaudio

    real = miniaudio.stream_any

    def boom(*args, **kwargs):
        raise IOError("underrun")

    engine3 = make_engine()
    engine3.station = {"codec": "mp3", "url_resolved": "http://example/x.mp3"}
    engine3._decode_alive = True
    miniaudio.stream_any = boom
    try:
        worker3 = threading.Thread(
            target=engine3._decode_loop, args=(object(), None), daemon=True)
        worker3.start()
        time.sleep(0.35)
        alive = engine3._decode_alive
        engine3._stop_evt.set()
        worker3.join(2.0)
    finally:
        miniaudio.stream_any = real
    (ok if alive else fail)("انقطاع بيانات قصير: المفكوك يبقى حياً")


# ---------------------------------------------------------------- الإشعارات والتسجيل

def notify_record_tests():
    head("الإشعارات والتسجيل: إشعار واحد لكل عنوان، وسجل يقول أين الملف وكم دام")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    import tempfile
    import time as _time

    from PyQt5.QtWidgets import QApplication

    import radio_dragon

    radio_dragon.install_qt_message_filter()
    app = QApplication.instance() or QApplication([])
    window = radio_dragon.RadioWindow()
    window.show()
    app.processEvents()

    class FakeEngine:
        def __init__(self):
            self.station = {"name": "محطة تجريبية"}
            self.device_name = ""
            self.prebuffer = 5
            self.reconnects = 0
            self.rebuilds = 0
            self.playing_flag = True
            self.recording_flag = False
            self.stop_path = ""

        def playing(self):
            return self.playing_flag

        def recording(self):
            return self.recording_flag

        def start_recording(self, path):
            self.recording_flag = True
            self.stop_path = path
            return True

        def stop_recording(self):
            self.recording_flag = False
            return self.stop_path

        def play(self, station, alternates=None):
            self.station = station
            self.alternates = list(alternates or [])

        def stop(self):
            self.playing_flag = False

        def devices(self):
            return []

    window.engine = FakeEngine()

    # 1) الإشعار: مرة واحدة لكل عنوان، ومن الصينية إن وُجدت
    class FakeTray:
        def __init__(self):
            self.messages = []

        def showMessage(self, title, body, icon=None, msecs=0):
            self.messages.append((title, body))

    tray = FakeTray()
    window.tray = tray
    window._notified_title = ""
    window._notify_track("أغنية أولى")
    window._notify_track("أغنية أولى")
    (ok if len(tray.messages) == 1 else fail)(
        "إشعار واحد لكل عنوان جديد", "%d إشعار" % len(tray.messages))
    (ok if tray.messages and "محطة تجريبية" in tray.messages[0][1]
        and "أغنية أولى" in tray.messages[0][1] else fail)(
        "الإشعار يحمل اسم المحطة والعنوان", str(tray.messages[:1]))
    window._notify_track("أغنية ثانية")
    (ok if len(tray.messages) == 2 else fail)(
        "عنوان جديد يعني إشعاراً جديداً", "%d إشعار" % len(tray.messages))

    # 2) بلا صينية: سطر الحالة والسجل، بلا استثناء
    window.tray = None
    window._notified_title = ""
    before = len(window.log_lines)
    window._notify_track("أغنية ثالثة")
    status = window.status.toPlainText()
    logged = " ".join(window.log_lines[before:])
    (ok if "أغنية ثالثة" in status else fail)("بلا صينية: سطر الحالة يحمل العنوان", status[:60])
    (ok if "إشعار (سطر الحالة)" in logged else fail)("بلا صينية: السجل يذكر السبب", logged[:80])

    # 3) التسجيل: ملف حقيقي، وسطر سجل فيه المسار والمدة والحجم
    window.recording_started = _time.time() - 5.0
    window.engine.recording_flag = True
    handle, path = tempfile.mkstemp(suffix=".mp3")
    with os.fdopen(handle, "wb") as fh:
        fh.write(b"x" * 4096)
    window.engine.stop_path = path
    before = len(window.log_lines)
    window.toggle_record()
    logged = " ".join(window.log_lines[before:])
    (ok if path in logged else fail)("سطر التسجيل يحمل المسار الكامل", logged[:90])
    (ok if "4096 بايت" in logged else fail)("سطر التسجيل يحمل الحجم", logged[:90])
    (ok if "المدة 5" in logged or "المدة 4" in logged else fail)(
        "سطر التسجيل يحمل المدة", logged[:90])
    (ok if "انتهى التسجيل" in logged else fail)("سطر التسجيل واضح", logged[:60])
    try:
        os.remove(path)
    except Exception:
        pass

    # 4) تجهيز الإشعارات لا يرفع استثناءً في أي بيئة
    try:
        window._setup_tray()
        ok("تجهيز الإشعارات لا يرفع استثناءً")
    except Exception:
        fail("تجهيز الإشعارات لا يرفع استثناءً", traceback.format_exc(limit=2))

    window.close()
    app.processEvents()


# ---------------------------------------------------------------- مستويات الأجهزة المحفوظة

def device_levels_tests():
    head("مستويات الأجهزة: تُحفظ عند الضبط، وتُعاد عند التشغيل، ولا تُفرض على غير الملموس")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt5.QtWidgets import QApplication

    import radio_dragon

    radio_dragon.install_qt_message_filter()
    app = QApplication.instance() or QApplication([])
    window = radio_dragon.RadioWindow()
    window.show()
    app.processEvents()

    class FakeBackend:
        available = True
        reason = ""

        def __init__(self, levels):
            self.levels = dict(levels)
            self.set_calls = []

        def devices(self):
            return [("dev-vm", "Voicemeeter Input"), ("dev-spk", "Realtek Speakers")]

        def get_level(self, ident):
            return self.levels.get(ident)

        def set_level(self, ident, percent):
            self.set_calls.append((ident, percent))
            self.levels[ident] = int(percent)
            return True, int(percent), ""

    # 1) لا يُحفظ شيء قبل أن يضبط هو
    window.cfg["device_levels"] = []
    (ok if window.saved_device_levels() == [] else fail)(
        "لا مستويات محفوظة قبل أي ضبط", str(window.saved_device_levels()))

    window.remember_device_level("dev-vm", "Voicemeeter Input", 37)
    saved = window.saved_device_levels()
    fields = [(e["id"], e["name"], e["level"]) for e in saved]
    (ok if fields == [("dev-vm", "Voicemeeter Input", 37)] else fail)(
        "الحفظ عند الضبط يحمل المعرّف والاسم والمستوى", str(fields))

    window.remember_device_level("dev-vm", "Voicemeeter Input", 55)
    (ok if len(window.saved_device_levels()) == 1 else fail)(
        "ضبط ثانٍ لنفس الجهاز يستبدل لا يكرر", str(window.saved_device_levels()))

    # 2) شكل قديم من الإعدادات (معرّف بلا اسم) يُقرأ
    real_backend = radio_dragon.devicevolume_mod.DeviceVolume
    window.cfg["device_levels"] = [{"id": "dev-old", "level": 20}]
    old_shape = window.saved_device_levels()
    (ok if old_shape and old_shape[0]["level"] == 20 else fail)(
        "إعدادات بصيغة قديمة تُقرأ بلا استثناء", str(old_shape))
    (ok if old_shape and old_shape[0].get("legacy") else fail)(
        "سطر النسخة القديمة معلَّم ولا يُفرض", str(old_shape))
    fake0 = FakeBackend({"dev-old": 100})
    radio_dragon.devicevolume_mod.DeviceVolume = lambda log=None: fake0
    try:
        window.restore_device_levels("فحص")
    finally:
        radio_dragon.devicevolume_mod.DeviceVolume = real_backend
    (ok if fake0.set_calls == [] else fail)(
        "سطر النسخة القديمة لا يُفرض عند التشغيل", str(fake0.set_calls))

    # 3) الإعادة: تلمس المحفوظ، تتجاهل غيره، وتسكت عن الغائب
    fake = FakeBackend({"dev-vm": 100, "dev-spk": 90})
    radio_dragon.devicevolume_mod.DeviceVolume = lambda log=None: fake
    try:
        window.cfg["device_levels"] = [
            {"id": "dev-vm", "name": "Voicemeeter Input", "level": 37},
            {"id": "dev-gone", "name": "CABLE In 16ch", "level": 55},
        ]
        before = len(window.log_lines)
        status_before = window.status.toPlainText()
        window.restore_device_levels("فحص")
        logged = " ".join(window.log_lines[before:])
        status_after = window.status.toPlainText()
    finally:
        radio_dragon.devicevolume_mod.DeviceVolume = real_backend

    (ok if fake.set_calls == [("dev-vm", 37)] else fail)(
        "الإعادة تضبط المحفوظ وحده", str(fake.set_calls))
    (ok if fake.levels["dev-spk"] == 90 else fail)(
        "جهاز لم يلمسه بقي كما هو", str(fake.levels))
    (ok if "أُعيد المستوى المحفوظ" in logged else fail)(
        "السجل يذكر ما أُعيد", logged[:90])
    (ok if "غير موجود 1" in logged else fail)(
        "الجهاز الغائب يُحصى في السجل", logged[:140])
    (ok if status_after == status_before else fail)(
        "الجهاز الغائب لا يُنذر في سطر الحالة", status_after[:60])
    (ok if any(entry["id"] == "dev-gone" for entry in window.saved_device_levels()) else fail)(
        "مستوى الجهاز الغائب يبقى محفوظاً", str(window.saved_device_levels()))

    # 4) مستوى مطابق لا يُكتب من جديد
    fake2 = FakeBackend({"dev-vm": 37, "dev-spk": 90})
    radio_dragon.devicevolume_mod.DeviceVolume = lambda log=None: fake2
    try:
        window.cfg["device_levels"] = [{"id": "dev-vm", "name": "Voicemeeter Input", "level": 37}]
        window.restore_device_levels("فحص")
    finally:
        radio_dragon.devicevolume_mod.DeviceVolume = real_backend
    (ok if fake2.set_calls == [] else fail)(
        "مستوى مطابق لا يُكتب مرة ثانية", str(fake2.set_calls))

    # 5) من النافذة نفسها: تحريك المزلق يُحفظ، والصف الذي لم يُلمس لا يُحفظ
    fake3 = FakeBackend({"dev-vm": 100, "dev-spk": 90})
    kept = []
    dialog = radio_dragon.DeviceVolumeDialog(
        window, fake3, [], lambda message: None,
        on_level=lambda ident, name, level: kept.append((ident, name, level)),
        log=lambda message: None)
    row = dialog.rows[0]
    row.combo.setCurrentIndex(row.combo.findData("dev-vm"))
    row.slider.setValue(41)
    app.processEvents()
    (ok if kept and kept[-1][0] == "dev-vm" and kept[-1][2] == 41 else fail)(
        "تحريك المزلق في النافذة يُبلّغ بالجهاز والمستوى", str(kept))
    (ok if len(kept) == 1 else fail)(
        "الصف الذي لم يُلمس لا يُبلّغ بشيء", "%d إبلاغ" % len(kept))
    dialog.close()

    window.close()
    app.processEvents()


# ---------------------------------------------------------------- المخزن والتكيّف

def buffer_tests():
    head("المخزن: هدف يتعلّم من الشبكة، أول صوت محسوب، وإعادة اتصال بتراجع")
    import radio_engine as engine_mod

    # 1) السياسة: تكبر عند النفاد، وتصغر عند الاستقرار، وبين حدّين
    policy = engine_mod.BufferPolicy(12.0)
    (ok if policy.target == 12.0 else fail)("الهدف يبدأ من قيمة الإعداد", "%.1f" % policy.target)
    policy.on_underrun()
    (ok if policy.target > 12.0 else fail)("نفاد واحد يكبّر الهدف", "%.1f" % policy.target)
    for _ in range(20):
        policy.on_underrun()
    (ok if policy.target <= engine_mod.BufferPolicy.MAX else fail)(
        "الهدف لا يتجاوز الحد الأقصى", "%.1f" % policy.target)
    policy = engine_mod.BufferPolicy(20.0)
    policy.healthy_since = time.time() - (engine_mod.BufferPolicy.HEALTHY_SECONDS + 1)
    (ok if policy.on_healthy() and policy.target < 20.0 else fail)(
        "استقرار طويل يصغّر الهدف", "%.1f" % policy.target)
    for _ in range(40):
        policy.healthy_since = time.time() - (engine_mod.BufferPolicy.HEALTHY_SECONDS + 1)
        policy.on_healthy()
    (ok if policy.target >= engine_mod.BufferPolicy.MIN else fail)(
        "الهدف لا ينزل تحت الحد الأدنى", "%.1f" % policy.target)

    # 2) أول صوت: لا يبدأ قبل الهدف، ولا يصمت أكثر من المهلة على رابط بطيء
    class GrowingRing:
        closed = False

        def __init__(self, rate):
            self.rate = rate
            self.started = time.time()

        def size(self):
            return int(self.rate * (time.time() - self.started))

        def push(self, chunk):
            pass

        def close(self):
            pass

        def read(self, n, timeout=None):
            return b"\x00" * n

    def make_engine():
        engine = engine_mod.RadioEngine(
            log=lambda m: None, on_status=lambda t: None,
            on_now_playing=lambda t: None, on_stats=lambda *a: None)
        engine.station = {"bitrate": 128, "name": "فحص", "url_resolved": "http://x/y.mp3"}
        engine._bytes_per_second = lambda: 1000
        return engine

    old_pre, old_give = engine_mod.PREBUFFER_SECONDS, engine_mod.PREBUFFER_GIVE_UP
    old_min, old_max = engine_mod.PREBUFFER_MIN, engine_mod.PREBUFFER_MAX
    engine_mod.PREBUFFER_SECONDS, engine_mod.PREBUFFER_GIVE_UP = 2.0, 60.0
    engine_mod.PREBUFFER_MIN, engine_mod.PREBUFFER_MAX = 0.5, 60.0
    try:
        engine = make_engine()
        engine.prebuffer = 2
        engine._ring = GrowingRing(1000)  # ثانية واحدة لكل ثانية
        t0 = time.time()
        started = engine._wait_prebuffer()
        waited = time.time() - t0
        (ok if started and 1.6 <= waited <= 3.5 else fail)(
            "لا يبدأ قبل امتلاء الهدف كاملاً", "%.2f ث لهدف ثانيتين" % waited)

        # رابط بطيء: لا بدء مبكر أبداً، بل انتظار حتى الهدف أو خطأ صريح
        engine = make_engine()
        engine.prebuffer = 2
        engine._ring = GrowingRing(100)  # عشر ثوانٍ لثانية واحدة
        engine_mod.PREBUFFER_GIVE_UP = 1.0
        t0 = time.time()
        try:
            engine._wait_prebuffer()
            raised = False
        except IOError:
            raised = True
        waited = time.time() - t0
        (ok if raised and waited < 3.0 else fail)(
            "رابط بطيء: خطأ صريح بعد المهلة لا بدء بمخزن ناقص", "%.2f ث" % waited)
    finally:
        engine_mod.PREBUFFER_SECONDS, engine_mod.PREBUFFER_GIVE_UP = old_pre, old_give
        engine_mod.PREBUFFER_MIN, engine_mod.PREBUFFER_MAX = old_min, old_max

    # إعداد المستخدم: القيمة تُحترم، والحدود 5..60
    engine = make_engine()
    engine.prebuffer = 45
    engine._ring = GrowingRing(0)
    engine_mod.PREBUFFER_GIVE_UP = 0.3
    t0 = time.time()
    try:
        engine._wait_prebuffer()
        raised = False
    except IOError:
        raised = True
    waited = time.time() - t0
    (ok if raised and waited < 2.0 else fail)(
        "إعداد المستخدم يُقرأ في التخزين", "%.2f ث" % waited)
    engine_mod.PREBUFFER_GIVE_UP = old_give if 'old_give' in dir() else 180.0
    (ok if engine_mod.PREBUFFER_MIN == 5.0 and engine_mod.PREBUFFER_MAX == 60.0 else fail)(
        "حدود الإعداد 5 و60", "%s..%s" % (engine_mod.PREBUFFER_MIN, engine_mod.PREBUFFER_MAX))

    # 3) حساب المخزن: مشفّر + مفكوك
    engine = make_engine()
    engine._ring = GrowingRing(1000)
    engine._ring.started = time.time() - 3.0
    engine._fifo = type("F", (), {"level": lambda self: 44100 * 4 * 2})()
    fill = engine._fill_seconds()
    (ok if 4.5 <= fill <= 5.5 else fail)("المخزن يجمع المشفّر والمفكوك", "%.1f ث" % fill)

    # 4) إعادة الاتصال: تراجع لا كل نصف ثانية
    calls = []

    class Flaky:
        def __init__(self, url, meta_cb=None, **kw):
            calls.append(time.time())
            raise IOError("خادم مزدحم")

    original = engine_mod.IcyConnection
    engine_mod.IcyConnection = Flaky
    try:
        reader = engine_mod.StreamReader(
            "http://x/y.mp3", GrowingRing(0), "mp3", on_meta=lambda t: None,
            on_state=lambda t: None, recorder=None, on_bytes=lambda n: None)
        reader.start()
        time.sleep(4.5)
        reader.stop()
        reader.join(3.0)
    finally:
        engine_mod.IcyConnection = original
    gaps = [round(b - a, 2) for a, b in zip(calls, calls[1:])]
    # الأولى ثانية كاملة (لا نصف ثانية)، ثم تتضاعف: 1، 1، 2، 4
    # الأولى ثانية كاملة (لا نصف ثانية)، والأخيرة أطول: التراجع يعمل.
    # الحد 1.4 ث لا 1.8 لأن التشويش يضرب في 0.85.
    (ok if len(gaps) >= 3 and gaps[0] >= 0.7 and gaps[-1] >= 1.4 else fail)(
        "إعادة الاتصال تتراجع", "الفجوات: %s" % gaps)
    (ok if len(calls) <= 4 else fail)("لا محاولات كثيرة في خمس ثوان", "%d" % len(calls))

    # 5) الإحصاءات: السرعة والمخزن والهدف والحالة
    seen = []
    engine = engine_mod.RadioEngine(
        log=lambda m: None, on_status=lambda t: None,
        on_now_playing=lambda t: None, on_stats=lambda *a: seen.append(a))
    engine.station = {"bitrate": 128, "name": "فحص", "url_resolved": "http://x/y.mp3"}
    engine._ring = GrowingRing(0)
    engine._fifo = type("F", (), {"level": lambda self: 0})()
    engine.policy.target = 8.0
    engine._acc_start = time.time() - 2.0
    engine._acc_bytes = 32000
    engine._rate_reports = 5
    engine._count_bytes(0)
    (ok if seen and len(seen[-1]) == 4 and seen[-1][3] == "نفاد" else fail)(
        "الإحصاءات تحمل السرعة والمخزن والهدف والحالة", str(seen[-1]) if seen else "لا شيء")


# ---------------------------------------------------------------- معاودات الإقلاع

def early_callback_tests():
    head("معاودات مبكرة: النافذة تُبنى، وكل إشارة تُطلق قبل أي تشغيل، بلا خاصية ناقصة")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt5.QtWidgets import QApplication

    import radio_dragon

    radio_dragon.install_qt_message_filter()
    app = QApplication.instance() or QApplication([])
    window = radio_dragon.RadioWindow()

    # العطل الذي وصل المستخدم: خاصية تُقرأ قبل أن تُكتب.
    for name in ("_volume_attempt", "_last_logged_status", "_toggle_state",
                 "_notified_title", "_volume_warned", "_volume_problem",
                 "_last_volume_error", "_last_title_announce"):
        (ok if hasattr(window, name) else fail)(
            "الخاصية %s موجودة بعد البناء" % name)

    class PlayingEngine:
        station = {"name": "فحص"}
        reconnects = 2
        device_name = ""

        def playing(self):
            return True

        def recording(self):
            return False

        def stop(self):
            pass

        def devices(self):
            return []

    window.engine = PlayingEngine()

    station = {"name": "محطة فحص", "url": "http://example/x.mp3",
               "url_resolved": "http://example/x.mp3", "codec": "mp3", "bitrate": 128}
    calls = [
        ("status", ("متوقف",)),
        ("status", ("يعمل: محطة فحص",)),
        ("stats", (0, 0, 0, "")),
        ("stats", (128, 3, 6, "قليل")),
        ("now_playing", ("عنوان تجريبي",)),
        ("stations", ("country", [], "")),
        ("stations", ("country", [station], "")),
        ("countries", ([], "خطأ شبكة")),
        ("devices", ([], "لا أجهزة")),
        ("played", (station,)),
        ("audio_started", ()),
        ("announce", ("نص",)),
        ("logline", ("سطر",)),
        ("volume_ready", (False, "", "pycaw غير مثبتة")),
        ("volume_ready", (True, "1.0", "")),
        # هذا بالضبط ما أسقط البرنامج عند المستخدم: نتيجة صوت بلا محاولة سابقة
        ("volume_result", (False, 50, "لا جلسة صوت")),
        ("volume_result", (True, 50, "")),
        ("volume_result", (False, 50, "لا جلسة صوت")),
        ("volume_result", (False, 50, "لا جلسة صوت")),
        ("volume_result", (False, 50, "لا جلسة صوت")),
    ]
    broken = []
    for name, args in calls:
        if not HAS_AUDIO and name in ("audio_started", "volume_result"):
            # بلا مخرج صوت يلمس pycaw جهازاً غير موجود فينهار كل الفحص.
            print("تخطٍّ: إشارة %s بلا مخرج صوت" % name, flush=True)
            continue
        # أثر لكل إشارة: لو انهارت العملية على ويندوز في المنتصف، فآخر سطر
        # في التقرير يسمّي الإشارة التي انهارت عندها، بدل تخمين الموضع.
        print("إشارة: %s%s" % (name, args[:1]), flush=True)
        try:
            getattr(window.bridge, name).emit(*args)
            app.processEvents()
        except Exception as exc:
            broken.append("%s%s: %s: %s" % (name, args[:1], exc.__class__.__name__, exc))
    (ok if not broken else fail)("كل الإشارات المبكرة تعمل", "؛ ".join(broken[:3]))

    for method, args in (
        ("_update_toggle", ()),
        ("_refresh_status", ()),
        ("_set_toggle", ("idle",)),
        ("_set_toggle", ("playing",)),
        ("_log_status_change", ("حالة",)),
        ("_engine_log", ("سطر فحص",)),
        ("_volume_idle_hint", ()),
        ("_announce_volume", ("نص",)),
    ):
        try:
            getattr(window, method)(*args)
            app.processEvents()
        except Exception as exc:
            broken.append("%s: %s: %s" % (method, exc.__class__.__name__, exc))
    (ok if not broken else fail)("معاودات الحالة تعمل قبل أي تشغيل", "؛ ".join(broken[:3]))

    # أربع محاولات صوت متتالية لا تُسقط شيئاً: العدّاد يزيد ثم يتوقف.
    (ok if window._volume_attempt >= 3 else fail)(
        "عدّاد محاولات الصوت يعمل", str(window._volume_attempt))

    window.close()
    app.processEvents()


# ---------------------------------------------------------------- الإقلاع

def startup_tests():
    """بناء النافذة في ثلاث بيئات: بلا pycaw، ومعها، ومعها وهي ترفع استثناءً."""
    head("الإقلاع: النافذة تُبنى في كل بيئة")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt5.QtWidgets import QApplication

    import importlib
    import types

    import radio_dragon

    radio_dragon.install_qt_message_filter()
    app = QApplication.instance() or QApplication([])
    original = radio_dragon.volume_mod

    def make_module(label, raising):
        class Utilities:
            @classmethod
            def GetAllSessions(cls):
                if raising:
                    raise OSError("CoInitialize has not been called")
                return []

            @classmethod
            def GetAllDevices(cls, *args, **kwargs):
                return []

        class Session:
            def __init__(self, ctl):
                self.ctl = ctl

        pkg = types.ModuleType("pycaw")
        pkg.__version__ = "fake"
        inner = types.ModuleType("pycaw.pycaw")
        inner.AudioUtilities = Utilities
        utils = types.ModuleType("pycaw.utils")
        utils.AudioSession = Session
        api = types.ModuleType("pycaw.api")
        policy = types.ModuleType("pycaw.api.audiopolicy")
        policy.IAudioSessionControl2 = object
        for name, mod in (("pycaw", pkg), ("pycaw.pycaw", inner), ("pycaw.utils", utils),
                          ("pycaw.api", api), ("pycaw.api.audiopolicy", policy)):
            sys.modules[name] = mod
        sys.modules.pop("volume", None)
        return importlib.import_module("volume")

    platform_value, real_platform = _win_platform()
    sys.platform = platform_value
    try:
        for label, raising in (("pycaw موجودة بلا جلسات", False),
                               ("pycaw ترفع استثناءً عند القراءة", True)):
            module = make_module(label, raising)
            radio_dragon.volume_mod = module
            try:
                window = radio_dragon.RadioWindow()
                window.show()
                app.processEvents()
                (ok if window.isVisible() else fail)("بناء النافذة: %s" % label)
                window.close()
                app.processEvents()
            except Exception:
                fail("بناء النافذة: %s" % label, traceback.format_exc(limit=2))
            control = module.VolumeControl(log=lambda m: None)
            if raising:
                (ok if not control.available else fail)(
                    "تحكم لا يرفع استثناءً حين تفشل القراءة", control.reason[:70])
                notes = " ".join(getattr(control, "scan_notes", []))
                (ok if "CoInitialize" in notes or "تعذر" in (control.reason or "") else fail)(
                    "عطل القراءة مسجَّل لا مبتلَع", (notes or control.reason or "")[:70])
    finally:
        sys.platform = real_platform
        radio_dragon.volume_mod = original
        for name in ("volume", "devicevolume"):
            sys.modules.pop(name, None)


# ---------------------------------------------------------------- الأداء

def perf_tests():
    """أرقام قبل/بعد لثقل الواجهة: كلفة COM محاكاة (3 مللي لكل تعداد جهاز)."""
    head("الأداء: كلفة الضبط، عدد الضبط في السحبة، وحجب خيط الواجهة")
    import time as _time

    DEVICE_COST = 0.003   # تعداد جلسات جهاز واحد
    WRITE_COST = 0.001    # كتابة/قراءة مستوى

    class Ctl:
        def __init__(self):
            self.volume = 1.0
            self.mute = False

        def GetMasterVolume(self):
            _time.sleep(WRITE_COST)
            return self.volume

        def SetMasterVolume(self, level, ctx):
            _time.sleep(WRITE_COST)
            self.volume = level

        def SetMute(self, flag, ctx):
            self.mute = flag

        def GetMute(self):
            return self.mute

    class Session:
        def __init__(self, ctl, ident):
            self.ctl = ctl
            self.InstanceIdentifier = ident
            self.State = 1
            self.ProcessId = os.getpid()

        @property
        def SimpleAudioVolume(self):
            return self.ctl

    class Enumerator:
        def __init__(self, sessions):
            self._sessions = sessions

        def GetCount(self):
            return len(self._sessions)

        def GetSession(self, index):
            return Control2(self._sessions[index])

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
            return self._s.ctl

    class Manager:
        def __init__(self, sessions):
            self._sessions = sessions

        def GetSessionEnumerator(self):
            _time.sleep(DEVICE_COST)
            return Enumerator(self._sessions)

    class Device:
        def __init__(self, name, sessions):
            self.id = "id-" + name
            self.FriendlyName = name
            self.state = 1
            self.AudioSessionManager = Manager(sessions)

    def build(count=16):
        ctl = Ctl()
        mine = [Session(ctl, "mine")]
        devices = [Device("جهاز %d" % i, mine if i == 0 else []) for i in range(count)]

        class Utilities:
            @classmethod
            def GetAllSessions(cls):
                return list(mine)

            @classmethod
            def GetAllDevices(cls, *args, **kwargs):
                return list(devices)

        import types

        pkg = types.ModuleType("pycaw")
        pkg.__version__ = "fake"
        inner = types.ModuleType("pycaw.pycaw")
        inner.AudioUtilities = Utilities
        utils = types.ModuleType("pycaw.utils")
        utils.AudioSession = Session
        api = types.ModuleType("pycaw.api")
        policy = types.ModuleType("pycaw.api.audiopolicy")
        policy.IAudioSessionControl2 = object
        for name, mod in (("pycaw", pkg), ("pycaw.pycaw", inner), ("pycaw.utils", utils),
                          ("pycaw.api", api), ("pycaw.api.audiopolicy", policy)):
            sys.modules[name] = mod
        sys.modules.pop("volume", None)
        import importlib

        return importlib.import_module("volume"), ctl

    platform_value, real_platform = _win_platform()
    sys.platform = platform_value
    try:
        volume, ctl = build()
        control = volume.VolumeControl(log=lambda m: None)
        control.level = 50
        # ما كان يفعله الكود القديم في كل ضبط: تعداد كل الأجهزة والجلسات
        started = _time.perf_counter()
        control._enumerate(full=True)
        full_enum = (_time.perf_counter() - started) * 1000
        started = _time.perf_counter()
        control.set(50)                      # أول ضبط: الجهاز الافتراضي وحده
        first = (_time.perf_counter() - started) * 1000
        started = _time.perf_counter()
        for level in (45, 40, 35):
            control.set(level)               # جلسة محفوظة: بلا تعداد
        reused = (_time.perf_counter() - started) * 1000 / 3
        print("تعداد كامل (16 جهازاً، ما كان يحدث في كل ضبط): %.0f مللي" % full_enum, flush=True)
        print("أول ضبط الآن (الافتراضي وحده): %.0f مللي" % first, flush=True)
        print("ضبط لاحق (جلسة محفوظة): %.1f مللي" % reused, flush=True)
        (ok if reused < max(1.0, full_enum / 3) else fail)(
            "الجلسة المحفوظة أرخص من تعداد كامل",
            "%.1f مللي مقابل %.0f مللي" % (reused, full_enum))
        HIGHLIGHTS.append("الضبط: تعداد كامل %.0f مللي، الآن %.1f مللي لكل ضبط"
                          % (full_enum, reused))
    finally:
        sys.platform = real_platform
        for name in ("volume", "devicevolume"):
            sys.modules.pop(name, None)

    # خيط الضبط: سحبة من عشر خطوات ⇒ ضبط واحد، والواجهة لا تُحجب
    import radio_dragon

    class SlowControl:
        def __init__(self):
            self.calls = []
            self.session_level = 50
            self.reason = ""
            self.import_ok = True
            self.pycaw_version = "fake"

        def set(self, level):
            _time.sleep(0.04)
            self.calls.append(level)
            return True

    bridge = radio_dragon.Bridge()
    setter = radio_dragon.VolumeSetter(bridge, lambda m: None)
    slow = SlowControl()
    setter.control = slow

    def fake_run():
        import queue as _queue

        while not setter._halt:
            setter._wake.wait(0.5)
            setter._wake.clear()
            if setter._halt:
                break
            with setter._lock:
                level = setter._pending
                setter._pending = None
            if level is None:
                continue
            setter.control.set(level)

    setter.run = fake_run
    setter.start()
    started = _time.perf_counter()
    for level in range(60, 70):
        setter.post(level)                   # عشر خطوات سريعة
    blocked = (_time.perf_counter() - started) * 1000
    _time.sleep(0.3)
    setter.stop()
    setter.join(2)
    (ok if len(slow.calls) <= 2 else fail)(
        "سحبة من عشر خطوات: ضبط واحد أو اثنان", "%d ضبط" % len(slow.calls))
    (ok if blocked < 20 else fail)(
        "الواجهة لا تُحجب أثناء السحبة", "%.0f مللي لعشر خطوات" % blocked)
    HIGHLIGHTS.append("سحبة عشر خطوات: %d ضبط، %0.f مللي على خيط الواجهة"
                      % (len(slow.calls), blocked))
    print("عشر خطوات: %d ضبط، وحجب الواجهة %.1f مللي" % (len(slow.calls), blocked), flush=True)


# ---------------------------------------------------------------- النافذة بلا pycaw

def dialog_missing_tests():
    head("النافذة تفتح وتقول السبب حين تكون pycaw غائبة")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt5.QtWidgets import QApplication, QLabel

    import radio_dragon

    radio_dragon.install_qt_message_filter()
    app = QApplication.instance() or QApplication([])

    class Backend:
        available = False
        import_ok = False
        reason = "مكتبة pycaw غير مثبتة أو لا تُستورد: No module named 'pycaw'"

        def devices(self):
            return []

        def get_level(self, ident):
            return None

        def set_level(self, ident, percent):
            return False, None, "غير متاح"

        def describe(self):
            return "مستوى الأجهزة: " + self.reason

    diag = r"C:\Users\PRO\AppData\Roaming\RadioDragon\volume-diag.txt"
    dialog = radio_dragon.DeviceVolumeDialog(None, Backend(), [], lambda text: None, diag_path=diag)
    texts = " ".join(label.text() for label in dialog.findChildren(QLabel))
    (ok if "pycaw" in texts else fail)("النافذة تشرح السبب", texts[:100])
    (ok if "pip install pycaw" in texts else fail)("النافذة تعطي الأمر الذي يصلحه")
    (ok if dialog.rows == [] else fail)("لا أسطر وهمية بلا مكتبة", "%d سطر" % len(dialog.rows))
    (ok if "volume-diag.txt" in texts else fail)("النافذة تدل على ملف التشخيص")
    dialog.close()

    opened = []
    original = radio_dragon.DeviceVolumeDialog

    class Recorder(original):
        def __init__(self, *args, **kwargs):
            opened.append(True)
            super().__init__(*args, **kwargs)

        def exec_(self):
            return 0

    radio_dragon.DeviceVolumeDialog = Recorder
    window = radio_dragon.RadioWindow()
    window.device_volume = Backend()
    spoken = []
    window.bridge.announce.connect(spoken.append)
    try:
        window.open_device_volumes()
        (ok if opened else fail)("زر مستوى الأجهزة يفتح النافذة رغم غياب pycaw")
        (ok if any("pycaw" in line or "غير متاح" in line for line in spoken) else fail)(
            "الزر يقول السبب بصوت NVDA", str(spoken[-1:])[:100])
    finally:
        radio_dragon.DeviceVolumeDialog = original
        window.close()
        app.processEvents()

    # عطل دائم عند الإقلاع: السبب في سطر الحالة، ونطق مرة واحدة فقط
    second = radio_dragon.RadioWindow()
    second.volume = Backend()
    second._volume_warned = False
    second._volume_problem = ""
    spoken_startup = []
    second.bridge.announce.connect(spoken_startup.append)
    try:
        second._volume_startup()
        (ok if "الصوت معطّل" in second._volume_problem else fail)(
            "الإقلاع: العطل مكتوب في سطر الحالة", second._volume_problem)
        (ok if len(spoken_startup) == 1 else fail)(
            "الإقلاع: نطق واحد", "%d نطق" % len(spoken_startup))
        (ok if "pip install pycaw" in spoken_startup[0] else fail)(
            "الإقلاع: النطق يعطي الأمر الذي يصلحه", spoken_startup[0][:100])
        second._volume_startup()
        (ok if len(spoken_startup) == 1 else fail)(
            "الإقلاع: لا يتكرر النطق مع كل فحص", "%d نطق" % len(spoken_startup))
    finally:
        second.close()
        app.processEvents()

# ---------------------------------------------------------------- التشغيل

def main():
    console = sys.__stdout__ or sys.stdout
    path = report_path()
    handle = None
    try:
        handle = open(path, "w", encoding="utf-8")
    except Exception:
        handle = None
    if handle is not None:
        sys.stdout = _FileOnly(handle)

    probe_pycaw_version()
    code = 1
    started = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        print("فحص راديو التنين — %s" % started, flush=True)
        print("المفسّر: %s" % sys.executable, flush=True)
        code = _run_all()
    except SystemExit:
        raise
    except BaseException:
        fail("الفحص نفسه", traceback.format_exc())
        code = 1
    finally:
        try:
            if handle is not None:
                print("— نهاية التقرير —", flush=True)
        except Exception:
            pass
        sys.stdout = console
        if handle is not None:
            try:
                handle.close()
            except Exception:
                pass

    _print_summary(path, started, code)
    return code


def _print_summary(path, started, code):
    """على الشاشة: سطران عن البيئة، ثم النتيجة، ثم مسار الملف. لا شيء آخر."""
    console = sys.__stdout__ or sys.stdout
    lines = []
    lines.append("")
    lines.append("راديو التنين — فحص الصوت (%s)" % started)
    try:
        from PyQt5.QtCore import PYQT_VERSION_STR

        pyqt = PYQT_VERSION_STR
    except Exception:
        pyqt = "؟"
    pycaw = PYCAW_VERSION or "غير مثبتة"
    lines.append("بايثون %s | PyQt5 %s | pycaw %s"
                 % (sys.version.split()[0], pyqt, pycaw))
    for line in HIGHLIGHTS[-12:]:
        lines.append(line)
    if FAILURES:
        # أسماء الفشل تُعاد هنا صريحة، فسجل CI لا يُظهر إلا آخر الأسطر.
        for name in FAILURES:
            lines.append("FAIL  %s" % name)
        lines.append("النتيجة: فشل %d" % len(FAILURES))
    else:
        lines.append("النتيجة: لا فشل%s" % (" (تخطٍّ: %d)" % len(SKIPS) if SKIPS else ""))
    lines.append("")
    lines.append("التقرير الكامل في هذا الملف، أرسله كما هو:")
    lines.append(path)
    for line in lines:
        try:
            print(line, file=console, flush=True)
        except Exception:
            pass


def _run_all():
    watchdog(600)
    print("فحص راديو التنين على ويندوز", flush=True)
    is_windows = env_report()
    import volume as volume_mod

    global HAS_AUDIO
    if is_windows:
        HAS_AUDIO = audio_endpoint_count() > 0
        if not HAS_AUDIO:
            skip("فحوص الصوت الحقيقية على هذا الجهاز",
                 "لا مخرج صوت هنا؛ تُفحص على جهاز المستخدم بأمر python win_check.py")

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

    missing_pycaw_tests()
    try:
        engine_storm_tests()
    except Exception:
        fail("فحص عاصفة إعادة البناء", traceback.format_exc(limit=3))
    logic_tests(volume_mod)
    extra_logic_tests()
    device_logic_tests()
    if is_windows:
        import devicevolume as devicevolume_mod

        real_device_roundtrip(devicevolume_mod)

    try:
        ui_tests()
        dialog_missing_tests()
        focus_chain_tests()
        startup_tests()
        notify_record_tests()
        device_levels_tests()
        buffer_tests()
        if is_windows:
            run_section_in_child("early_signals")
        else:
            early_callback_tests()
        perf_tests()
    except Exception:
        fail("فحص الواجهة", traceback.format_exc(limit=3))

    # لقطة كاملة للأجهزة والجلسات داخل التقرير نفسه
    try:
        if not HAS_AUDIO:
            raise RuntimeError("لا مخرج صوت على هذا الجهاز")
        control = volume_mod.VolumeControl(log=lambda m: None)
        print("\n=== لقطة الأجهزة والجلسات ===", flush=True)
        print(volume_mod.diagnostics_text(control, None, "win_check"), flush=True)
    except Exception:
        print("تعذرت لقطة الأجهزة: %s" % traceback.format_exc(limit=2), flush=True)

    # سطر حكم بالإنجليزية: قارئ سير العمل لا يعتمد على ترميز العربية.
    try:
        with open(os.path.join(HERE, "win-check-verdict.txt"), "w", encoding="ascii") as fh:
            fh.write("failures=%d\nskips=%d\n" % (len(FAILURES), len(SKIPS)))
    except Exception:
        pass
    head("النتيجة")
    print("فشل: %d" % len(FAILURES), flush=True)
    if FAILURES:
        for name in FAILURES:
            print("  - %s" % name, flush=True)
    print("تخطٍّ: %d" % len(SKIPS), flush=True)
    for name in SKIPS:
        print("  - %s" % name, flush=True)
    return 1 if FAILURES else 0


def _child_main(section, report_file):
    """وضع الطفل: قسم واحد، وتقريره في الملف الذي يعطيه الأب."""
    global HAS_AUDIO
    HAS_AUDIO = True
    handle = open(report_file, "w", encoding="utf-8")
    sys.stdout = _FileOnly(handle)
    try:
        if section == "early_signals":
            early_callback_tests()
    except BaseException:
        print("FAIL  قسم %s" % section, flush=True)
        print(traceback.format_exc(limit=3), flush=True)
    finally:
        try:
            sys.stdout.flush()
            handle.close()
        except Exception:
            pass
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    if "--section" in sys.argv:
        _sec = sys.argv[sys.argv.index("--section") + 1]
        _rep = sys.argv[sys.argv.index("--child-report") + 1]
        _code = _child_main(_sec, _rep)
        sys.stdout.flush()
        os._exit(_code)
    code = main()
    sys.stdout.flush()
    sys.stderr.flush()
    # تنظيف Qt على منصة offscreen في ويندوز كان ينهي العملية بـ 0xC0000409
    # بعد أن يكون الحكم قد صدر وكُتب التقرير، فيبدو الفحص فاشلاً وهو ناجح.
    # نغلق النوافذ صراحةً، ثم نخرج بالرمز المحسوب بلا انتظار تنظيف قد ينهار.
    try:
        from PyQt5.QtWidgets import QApplication
        app = QApplication.instance()
        if app is not None:
            app.closeAllWindows()
            app.processEvents()
    except Exception:
        pass
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)
