# -*- coding: utf-8 -*-
"""مستوى صوت البرنامج عبر Windows Core Audio (pycaw).

لا يمسّ عيّنات الصوت ولا يعالجها: يضبط جلسة الصوت الخاصة بالبرنامج في ويندوز،
وهي نفس الجلسة التي يظهرها خلاط الصوت في النظام.

ما يتولاه هذا الملف، وكل واحد منها كان عطلاً حقيقياً في نسخة سابقة:

1. لا يفشل بهدوء أبداً. إن تعذّر مسار الصوت يقول السبب بالعربية (مع كود
   ويندوز حين يعطي كوداً) في سطر الحالة، وينطقه مرة، ويكتب ملف تشخيص كامل.
2. يبحث عن الجلسة في كل أجهزة الإخراج، لا في الجهاز الافتراضي وحده:
   AudioUtilities.GetAllSessions() يرى جلسات الجهاز الافتراضي فقط، فإذا شغّل
   المستخدم الصوت على جهاز اختاره بنفسه لم تكن الجلسة مرئية.
3. يعيد البحث عن الجلسة قبل كل ضبط، لأن ويندوز ينشئ جلسة جديدة كلما بدأ البث
   من جديد، والواجهة القديمة تبقى تقبل الأوامر بلا أثر.
4. يطابق جلسات العملية نفسها وأبناءها (إن شغّل الصوتَ عمليةٌ تابعة).
5. يقرأ المستوى بعد ضبطه، ويتحقق أنه وصل فعلاً، ويعيد المحاولة مرة واحدة،
   ويرفع كتم الجلسة إن كانت مكتومة.
"""

import os
import sys
import threading
import time

# تهيئة pycaw/comtypes من خيطين في اللحظة نفسها كانت طريقاً لسقوط صامت:
# الخيط الرئيسي يبني التحكم، وخيط الضبط يبني تحكماً آخر. نُسلسل التهيئة.
_INIT_LOCK = threading.Lock()

# أكواد ويندوز التي تشرح سبب الفشل.
# المصدر: Microsoft Learn — General Audio Error Codes
# https://learn.microsoft.com/en-us/previous-versions/ee416798(v=vs.85)
HRESULTS = {
    0x88890004: "الجلسة انتهت أو تغيّر جهاز الصوت",
    0x88890008: "صيغة الصوت غير مدعومة على هذا الجهاز",
    0x8889000A: "الجهاز مستخدم الآن في الوضع الحصري من برنامج آخر",
    0x8889000E: "ويندوز لا يسمح بالوضع الحصري على هذا الجهاز",
    0x8889000F: "تعذر إنشاء نقطة الصوت على هذا الجهاز",
    0x88890010: "خدمة الصوت في ويندوز متوقفة",
    0x80070005: "ويندوز رفض الإذن",
}


VOLUME_WAITING = "بانتظار جهاز التشغيل"


def _hresult(exc):
    """كود ويندوز من الاستثناء، إن كان فيه كود."""
    values = [getattr(exc, "hresult", None)]
    if getattr(exc, "args", None):
        values.append(exc.args[0])
    for value in values:
        if isinstance(value, int) and not isinstance(value, bool):
            return value & 0xFFFFFFFF
    return None


def explain(exc):
    """سبب الفشل بالعربية، مع كود ويندوز إن وُجد."""
    if exc is None:
        return "سبب غير معروف"
    code = _hresult(exc)
    text = str(exc).strip()
    if code is not None and code in HRESULTS:
        return "%s (0x%08X)" % (HRESULTS[code], code)
    if code is not None:
        return "%s (0x%08X)" % (text or "رفض ويندوز الطلب", code)
    return text or exc.__class__.__name__


def import_probe():
    """هل تُستورد pycaw الآن؟ (نجاح، الإصدار، نص الخطأ، مسار المكتبة).

    فحص جديد في كل مرة، لا نتيجة محفوظة من بدء التشغيل: هو نفس السؤال الذي
    يُطرح عند التشخيص، وجوابه يجب أن يكون جواب اللحظة.
    """
    try:
        import pycaw

        from pycaw.pycaw import AudioUtilities  # noqa: F401
    except Exception as exc:
        return False, "", "%s: %s" % (exc.__class__.__name__, exc), ""
    version = str(getattr(pycaw, "__version__", "") or "")
    if not version:
        try:
            from importlib.metadata import version as package_version

            version = package_version("pycaw")
        except Exception:
            version = "مثبتة"
    return True, version, "", getattr(pycaw, "__file__", "") or ""


def _process_name(pid):
    try:
        import psutil

        return psutil.Process(int(pid)).name()
    except Exception:
        return ""


def _device_name(device):
    try:
        name = device.FriendlyName
    except Exception:
        name = ""
    return str(name or "جهاز بلا اسم")


def _device_state(device):
    try:
        state = device.state
        return int(getattr(state, "value", state))
    except Exception:
        return None


def _device_id(device):
    try:
        return str(device.id)
    except Exception:
        return ""


class VolumeControl:
    def __init__(self, log, device_hint=""):
        self.log = log
        self.available = False
        self.level = 100
        self.reason = ""
        self.last_result = ""
        self.last_attempt = {}
        self.pycaw_version = ""
        self.pycaw_error = ""
        self.sessions_seen = 0
        self.devices_seen = 0
        self.muted = None
        self.session_level = None
        self.session_pid = None
        self.session_device = ""
        self._session_state = None
        self.device_hint = device_hint or ""
        # الجهاز الذي فتحه المحرّك فعلاً. سقوط مستوى الجهاز لا يلمس غيره أبداً.
        self.opened_device_name = ""
        self.opened_device_id = ""
        self.attempts = 0
        self.write_attempts = 0
        self.generation = 0
        self.verify_again = False
        self.scan_data = []
        self.scan_notes = []
        self._logged_notes = set()
        self.exclusive = ""
        # لا جلسة للبرنامج على الجهاز المختار: نضبط مستوى الجهاز نفسه بدلاً منها.
        self.device_fallback = False
        self.device_fallback_name = ""
        # لا جلسة ولا جهاز معلن بعد: لا نرفض ولا نضبط جهازاً آخر، بل ننتظر
        # جهاز التشغيل ونضبطه حين يصل. الرفض كان يترك المستخدم بلا صوت.
        self.deferred = False
        self._defer_logged = False
        self._pid = os.getpid()
        self._ctl = None
        self._session_id = ""
        self._AudioUtilities = None
        self._AudioSession = None
        self._IAudioSessionControl2 = None
        if not sys.platform.startswith("win"):
            self.reason = "النظام ليس ويندوز"
            return
        with _INIT_LOCK:
            try:
                import pycaw

                from pycaw.pycaw import AudioUtilities
                from pycaw.utils import AudioSession
                from pycaw.api.audiopolicy import IAudioSessionControl2

                self._AudioUtilities = AudioUtilities
                self._AudioSession = AudioSession
                self._IAudioSessionControl2 = IAudioSessionControl2
                self.pycaw_version = str(getattr(pycaw, "__version__", "") or "")
                if not self.pycaw_version:
                    try:
                        from importlib.metadata import version as package_version

                        self.pycaw_version = package_version("pycaw")
                    except Exception:
                        self.pycaw_version = "مثبتة"
            except Exception as exc:
                self.pycaw_error = "%s: %s" % (exc.__class__.__name__, exc)
                self.reason = "مكتبة pycaw غير مثبتة أو لا تُستورد: %s" % self.pycaw_error
                self.log("التحكم بالصوت غير متاح: %s" % self.pycaw_error)
                return
        try:
            self.refresh()
        except Exception as exc:
            # أي عطل في COM عند البناء كان يمنع النافذة من الظهور أصلاً.
            # الآن يُسجَّل السبب ويبقى البرنامج يعمل بلا تحكم بالصوت.
            self.available = False
            self.reason = "تعذر قراءة جلسات الصوت عند البدء: %s" % explain(exc)
            self.log(self.reason)

    # ---------------- العمليات التي يحق لها أن تكون «البرنامج» ----------------

    @property
    def import_ok(self):
        """هل مكتبة pycaw موجودة وقابلة للاستيراد في هذا المفسّر؟"""
        return self._AudioUtilities is not None

    def _candidate_pids(self):
        """عملية البرنامج، وأي عملية تابعة لها تشغّل الصوت بدلاً منها."""
        pids = {self._pid}
        try:
            import psutil

            try:
                children = psutil.Process(self._pid).children(recursive=True)
            except Exception:
                children = []
            for child in children:
                try:
                    pids.add(int(child.pid))
                except Exception:
                    continue
        except Exception:
            pass
        return pids

    # ---------------- البحث عن الجلسات ----------------

    def _add_session(self, found, seen, session, device_name, collect, device_entry):
        try:
            ident = str(session.InstanceIdentifier)
        except Exception:
            ident = ""
        key = ident or "pid-%s-%s" % (getattr(session, "ProcessId", "?"), device_name)
        if key in seen:
            return
        seen.add(key)
        found.append((session, device_name))
        if not collect:
            return
        detail = {
            "pid": None,
            "process": "",
            "level": None,
            "muted": None,
            "state": None,
            "ident": ident,
            "matched": False,
        }
        try:
            detail["pid"] = int(session.ProcessId)
        except Exception:
            pass
        if detail["pid"] is not None:
            detail["process"] = _process_name(detail["pid"])
            detail["matched"] = detail["pid"] in self._candidate_pids()
        try:
            detail["state"] = int(session.State)
        except Exception:
            pass
        try:
            ctl = session.SimpleAudioVolume
            if ctl is not None:
                detail["level"] = int(round(float(ctl.GetMasterVolume()) * 100))
                detail["muted"] = bool(ctl.GetMute())
        except Exception as exc:
            detail["level_error"] = explain(exc)
        device_entry["sessions"].append(detail)

    def _note(self, text):
        """ملاحظة تُسجَّل مرة واحدة، لا مع كل ضبط.

        أجهزته فيها جهازان يرميان «The system cannot find the path specified»
        عند تعداد الجلسات؛ تكرار السطر مع كل حركة منزلق يجعل السجل غير مقروء.
        """
        self.scan_notes.append(text)
        key = text
        if key in self._logged_notes:
            return
        self._logged_notes.add(key)
        self.log(text)

    def _enumerate(self, collect=False, full=True):
        """كل جلسات هذا البرنامج على كل أجهزة الإخراج، النشطة أولاً."""
        found = []
        seen = set()
        self.sessions_seen = 0
        self.devices_seen = 0
        self.scan_notes = []
        if collect:
            self.scan_data = []
        if self._AudioUtilities is None:
            return found

        default_entry = {"name": "الجهاز الافتراضي", "id": "", "state": None,
                         "endpoint": None, "sessions": []}
        if collect:
            # الجهاز الافتراضي ليس سطراً وهمياً: نقرأ هويته ومستواه من نقطته الحقيقية.
            try:
                speakers = self._AudioUtilities.GetSpeakers()
                if speakers is not None:
                    default_entry["id"] = _device_id(speakers)
                    default_entry["name"] = "الجهاز الافتراضي (%s)" % _device_name(speakers)
                    default_entry["state"] = _device_state(speakers)
                    try:
                        default_entry["endpoint"] = int(
                            round(float(speakers.EndpointVolume.GetMasterVolumeLevelScalar()) * 100))
                        default_entry["endpoint_muted"] = bool(speakers.EndpointVolume.GetMute())
                    except Exception as exc:
                        default_entry["endpoint_error"] = explain(exc)
            except Exception as exc:
                self._note("تعذر قراءة الجهاز الافتراضي: %s" % explain(exc))
        try:
            for session in self._AudioUtilities.GetAllSessions():
                self.sessions_seen += 1
                self._add_session(found, seen, session, "الجهاز الافتراضي", collect, default_entry)
        except Exception as exc:
            self._note("تعذر قراءة جلسات الجهاز الافتراضي: %s" % explain(exc))
        if collect and default_entry["sessions"]:
            self.scan_data.append(default_entry)

        if not full:
            # الجهاز الافتراضي وحده: أسرع بكثير على جهاز فيه ثلاثون نقطة صوت.
            return found
        try:
            devices = self._AudioUtilities.GetAllDevices()
        except TypeError:
            try:
                devices = self._AudioUtilities.GetAllDevices(0)
            except Exception as exc:
                self.scan_notes.append("تعذر قراءة أجهزة الإخراج: %s" % explain(exc))
                return found
        except Exception as exc:
            self.scan_notes.append("تعذر قراءة أجهزة الإخراج: %s" % explain(exc))
            return found

        for device in devices or []:
            name = _device_name(device)
            state = _device_state(device)
            entry = {"name": name, "id": _device_id(device), "state": state,
                     "endpoint": None, "sessions": []}
            if state is not None and state != 1:
                # جهاز معطّل أو غير موصول: لا جلسات عليه.
                if collect:
                    self.scan_notes.append("%s: غير نشط (state=%s)" % (name, state))
                    self.scan_data.append(entry)
                continue
            self.devices_seen += 1
            if collect:
                try:
                    volume = device.EndpointVolume
                    if volume is not None:
                        entry["endpoint"] = int(
                            round(float(volume.GetMasterVolumeLevelScalar()) * 100))
                        entry["endpoint_muted"] = bool(volume.GetMute())
                except Exception as exc:
                    entry["endpoint_error"] = explain(exc)
            try:
                manager = device.AudioSessionManager
                if manager is None:
                    continue
                enumerator = manager.GetSessionEnumerator()
                count = enumerator.GetCount()
            except Exception as exc:
                self._note("%s: تعذر قراءة الجلسات: %s" % (name, explain(exc)))
                if collect:
                    self.scan_data.append(entry)
                continue
            for index in range(count):
                try:
                    control = enumerator.GetSession(index)
                    if control is None:
                        continue
                    control2 = control.QueryInterface(self._IAudioSessionControl2)
                    if control2 is None:
                        continue
                    session = self._AudioSession(control2)
                except Exception:
                    continue
                self.sessions_seen += 1
                self._add_session(found, seen, session, name, collect, entry)
            if collect:
                self.scan_data.append(entry)
        return found

    def _candidates(self, items):
        """جلسات هذا البرنامج وحدها، مرتّبة: النشطة أولاً، ثم التي على الجهاز المختار.

        الترتيب هو ما كان ناقصاً: الجلسة الأولى بالترتيب ليست بالضرورة الجلسة
        الحيّة. على جهاز فيه Voicemeeter وVB-Cable توجد جلسات قديمة كثيرة لنفس
        العملية، والقديمة تقبل الأمر ولا تغيّر شيئاً وتُرجع 100% عند القراءة.
        """
        pids = self._candidate_pids()
        found = []
        for session, device_name in items:
            try:
                pid = int(session.ProcessId)
            except Exception:
                continue
            if pid not in pids:
                continue
            try:
                state = int(session.State)
            except Exception:
                state = -1
            try:
                ident = str(session.InstanceIdentifier)
            except Exception:
                ident = ""
            found.append({
                "session": session,
                "device": device_name,
                "pid": pid,
                "state": state,
                "ident": ident,
            })
        hint = (self.device_hint or "").strip().lower()

        def score(item):
            value = 0
            if item["state"] == 1:
                value += 100
            if hint and item["device"] and hint in item["device"].lower():
                value += 50
            return value

        found.sort(key=score, reverse=True)
        return found

    def _adopt(self, candidate):
        """يأخذ واجهة الصوت من جلسة واحدة ويعيدها، أو None."""
        try:
            control = candidate["session"].SimpleAudioVolume
        except Exception as exc:
            self.log("جلسة %s بلا واجهة صوت: %s" % (candidate["ident"][-8:], explain(exc)))
            return None
        if control is None:
            return None
        self._ctl = control
        self._session_id = candidate["ident"]
        self._session_device = candidate["device"]
        self._session_pid = candidate["pid"]
        self._session_state = candidate["state"]
        return control

    def set_generation(self, value):
        """يتغيّر مع كل بث جديد أو تغيير جهاز: عندها فقط نعيد تعداد الجلسات.

        بدون هذا كان كل ضبط يعدّد كل الأجهزة والجلسات: عمل COM كثيف على خيط
        الواجهة مع كل حركة منزلق، وهو ما يجعل المنزلق ثقيلاً.
        """
        if value != self.generation:
            self.generation = value
            self._ctl = None
            self._session_id = ""

    def reconnect_import(self):
        """يعيد محاولة استيراد pycaw الآن.

        الكائن قد يكون بُني قبل تثبيت المكتبة، فيحمل سبباً قديماً: «pycaw غير
        مثبتة» بينما هي مثبتة ويعمل بها البرنامج. التشخيص يجب أن يقيس اللحظة.
        """
        if self._AudioUtilities is not None:
            return True
        if not sys.platform.startswith("win"):
            return False
        try:
            import pycaw

            from pycaw.pycaw import AudioUtilities
            from pycaw.utils import AudioSession
            from pycaw.api.audiopolicy import IAudioSessionControl2
        except Exception as exc:
            self.pycaw_error = "%s: %s" % (exc.__class__.__name__, exc)
            self.reason = "مكتبة pycaw غير مثبتة أو لا تُستورد: %s" % self.pycaw_error
            return False
        self._AudioUtilities = AudioUtilities
        self._AudioSession = AudioSession
        self._IAudioSessionControl2 = IAudioSessionControl2
        self.pycaw_version = str(getattr(pycaw, "__version__", "") or "")
        if not self.pycaw_version:
            try:
                from importlib.metadata import version as package_version

                self.pycaw_version = package_version("pycaw")
            except Exception:
                self.pycaw_version = "مثبتة"
        self.pycaw_error = ""
        self.reason = ""
        self.log("التحكم بالصوت: صار مسار الصوت متاحاً (pycaw %s)" % self.pycaw_version)
        return True

    def refresh(self):
        """يعيد البحث عن جلسة البرنامج. تُستدعى بعد بدء التشغيل وتغيير الجهاز."""
        if self._AudioUtilities is None:
            self.available = False
            return False
        candidates = self._candidates(self._enumerate())
        self._ctl = None
        if not candidates:
            self.available = False
            self.reason = "لم أجد جلسة صوت للبرنامج (%d جلسة على %d جهاز)" % (
                self.sessions_seen,
                self.devices_seen,
            )
            return False
        if self._adopt(candidates[0]) is None:
            self.available = False
            self.reason = "جلسة البرنامج موجودة لكن بلا واجهة صوت"
            return False
        self.available = True
        self.reason = ""
        self._read_state()
        return True

    def _read_state(self):
        """يقرأ مستوى الجلسة الحالي للمعلومة فقط، ولا يمسّ self.level.

        الخلط بينهما كان عطلاً حقيقياً: كل ضبط يمرّ بـ refresh فيقرأ مستوى
        الجلسة الحالي (100%) ويكتبه فوق المستوى المطلوب، فيُضبط الصوت على
        100% مهما حرّك المستخدم المنزلق، فلا يسمع أي تغيير.
        """
        if self._ctl is None:
            return
        try:
            self.session_level = int(round(self._ctl.GetMasterVolume() * 100))
        except Exception as exc:
            self.session_level = None
            self.log("تعذر قراءة مستوى الصوت: %s" % explain(exc))
        try:
            self.muted = bool(self._ctl.GetMute())
        except Exception:
            self.muted = None

    # ---------------- الضبط ----------------

    def _write(self, target, unmute):
        self.write_attempts += 1
        control = self._ctl
        control.SetMasterVolume(target, None)
        if unmute:
            control.SetMute(False, None)
        got = float(control.GetMasterVolume())
        if abs(got - target) > 0.02:
            if target < 0.99 and got >= 0.999:
                # واجهة ميتة: تقبل الأمر وتُرجع 100% دائماً. هذا بالضبط ما جعل
                # كل ضبط على جهازه يبدو فاشلاً بلا سبب ظاهر.
                raise IOError(
                    "القراءة بعد الضبط 100%% والمطلوب %d%% — الجلسة لا تستجيب"
                    % round(target * 100)
                )
            raise IOError(
                "القراءة بعد الضبط %d%% والمطلوب %d%%"
                % (round(got * 100), round(target * 100))
            )
        if not self.verify_again:
            return got
        # قراءة ثانية بعد لحظة: بعض الجلسات تقبل ثم يرتدّ المستوى.
        # تُجرى فقط عند التحقق الكامل (بدء البث والتشخيص)، لا مع كل حركة منزلق.
        time.sleep(0.03)
        again = float(control.GetMasterVolume())
        if abs(again - target) > 0.02:
            raise IOError(
                "المستوى ارتدّ بعد الضبط إلى %d%% والمطلوب %d%%"
                % (round(again * 100), round(target * 100))
            )
        if unmute:
            try:
                still_muted = bool(control.GetMute())
            except Exception:
                still_muted = False
            if still_muted:
                raise IOError("الجلسة بقيت مكتومة بعد رفع الصوت")
        return again

    def _probe_exclusive(self):
        """هل جهاز إخراج محتكر في الوضع الحصري؟ فحص قراءة فقط، عند الفشل فقط."""
        if self._AudioUtilities is None:
            return ""
        try:
            devices = self._AudioUtilities.GetAllDevices()
        except Exception:
            return ""
        for device in devices or []:
            state = _device_state(device)
            if state is not None and state != 1:
                continue
            try:
                device.EndpointVolume.GetMasterVolumeLevelScalar()
            except Exception as exc:
                if _hresult(exc) == 0x8889000A:
                    return _device_name(device)
        return ""

    def apply(self):
        """يضبط المستوى المطلوب ويقرأه مرتجعة. يعيد True فقط إذا وصل فعلاً.

        لا يُعاد استخدام واجهة جلسة بين ضبطين: كل ضبط يعدّد الجلسات من جديد،
        ويجرّب كل جلسة لهذه العملية حتى واحدة تقرأ المستوى المطلوب فعلاً.
        """
        self.attempts = 0
        self.write_attempts = 0
        if self._AudioUtilities is None and self.reconnect_import():
            self.refresh()
        if self._AudioUtilities is None:
            self.last_attempt = {
                "ok": False,
                "level": self.level,
                "read_back": None,
                "attempt": 0,
                "reason": self.reason or "مكتبة pycaw غير متاحة",
            }
            return False
        target = max(0.0, min(1.0, self.level / 100.0))
        unmute = self.level > 0
        reason = ""
        tried = 0
        # 1) الجلسة المحفوظة: أسرع طريق، بلا تعداد. تُبطَل عند تغيّر البث.
        if self._ctl is not None:
            try:
                got = self._write(target, unmute)
            except Exception as exc:
                reason = explain(exc)
                self.log("الصوت: الجلسة المحفوظة لم تقبل الضبط (%s)، سأعيد البحث" % reason)
                self._ctl = None
            else:
                self.available = True
                self.reason = ""
                self.session_level = int(round(got * 100))
                if unmute:
                    self.muted = False
                self.last_result = "طُلب %d%% فقرأ ويندوز %d%%" % (self.level, self.session_level)
                self.last_attempt = {
                    "ok": True, "level": self.level, "read_back": self.session_level,
                    "attempt": 1, "reason": "", "device": self._session_device,
                    "session": self._session_id,
                }
                self.log("الصوت: الجهاز=%s الجلسة=%s المطلوب=%d%% القراءة=%d%% النتيجة=نجاح"
                         % (self._session_device or "؟", self._session_id[-12:] or "؟",
                            self.level, self.session_level))
                return True
        for round_index in (1, 2):
            self.attempts = round_index
            candidates = self._candidates(self._enumerate(full=False))
            if not candidates:
                # لا جلسة على الجهاز الافتراضي: هنا يستحق المشي على كل الأجهزة.
                candidates = self._candidates(self._enumerate(full=True))
            if not candidates:
                # لا جلسة لنا على أي جهاز: مستوى الجهاز بدل الصمت.
                if self._device_fallback(target, unmute):
                    return True
                reason = "لم أجد جلسة صوت للبرنامج (%d جلسة على %d جهاز)" % (
                    self.sessions_seen,
                    self.devices_seen,
                )
                time.sleep(0.1)
                continue
            for candidate in candidates:
                tried += 1
                if self._adopt(candidate) is None:
                    continue
                try:
                    got = self._write(target, unmute)
                except Exception as exc:
                    reason = explain(exc)
                    self.log(
                        "الصوت: الجهاز=%s الجلسة=%s المطلوب=%d%% القراءة=%s النتيجة=فشل السبب=%s"
                        % (
                            candidate["device"] or "؟",
                            candidate["ident"][-12:] or "؟",
                            self.level,
                            self.session_level if self.session_level is not None else "؟",
                            reason,
                        )
                    )
                    self._ctl = None
                    continue
                self.available = True
                self.reason = ""
                self.session_level = int(round(got * 100))
                if unmute:
                    self.muted = False
                self.last_result = "طُلب %d%% فقرأ ويندوز %d%%" % (self.level, self.session_level)
                self.last_attempt = {
                    "ok": True,
                    "level": self.level,
                    "read_back": self.session_level,
                    "attempt": round_index,
                    "reason": "",
                    "device": self._session_device,
                    "session": self._session_id,
                }
                self.log(
                    "الصوت: الجهاز=%s الجلسة=%s المطلوب=%d%% القراءة=%d%% النتيجة=نجاح"
                    % (
                        self._session_device or "؟",
                        self._session_id[-12:] or "؟",
                        self.level,
                        self.session_level,
                    )
                )
                return True
            time.sleep(0.15)

        self.available = False
        self.exclusive = self._probe_exclusive()
        if self.exclusive:
            reason = "%s — الجهاز «%s» يبدو محتكراً في الوضع الحصري" % (reason, self.exclusive)
        self.reason = "تعذر ضبط مستوى الصوت: %s" % (reason or "سبب غير معروف")
        self.last_attempt = {
            "ok": False,
            "level": self.level,
            "read_back": self.session_level,
            "attempt": self.attempts,
            "reason": self.reason,
            "tried": tried,
        }
        self.log(
            "الصوت: المطلوب=%d%% النتيجة=فشل الجلسات_المجرّبة=%d السبب=%s"
            % (self.level, tried, self.reason)
        )
        return False

    def set_opened_device(self, name, device_id=""):
        """يسجّل الجهاز الذي فتحه المحرّك فعلاً، لا الذي طُلب فقط."""
        name = (name or "").strip()
        device_id = str(device_id or "").strip()
        if name != self.opened_device_name or device_id != self.opened_device_id:
            self._defer_logged = False
        self.opened_device_name = name
        self.opened_device_id = device_id

    @staticmethod
    def _norm_device(text):
        return " ".join((text or "").lower().replace("（", "(").replace("）", ")").split())

    def _match_opened_device(self, devices):
        """يعيد ((id، اسم)، "") للجهاز الذي فتحه المحرّك وحده، أو (None، سبب).

        لا اختيار «أول جهاز» ولا تخمين: جهاز واحد بالضبط أو لا شيء.
        """
        wanted_id = (self.opened_device_id or "").strip()
        wanted_name = self._norm_device(self.opened_device_name)
        if not wanted_name and not wanted_id:
            return None, "المحرّك لم يعلن بعد جهاز التشغيل"
        if wanted_id:
            for device_id, name in devices:
                if str(device_id).strip() == wanted_id:
                    return (device_id, name), ""
        if wanted_name:
            exact = [(i, n) for i, n in devices if self._norm_device(n) == wanted_name]
            if len(exact) == 1:
                return exact[0], ""
            if len(exact) > 1:
                return None, "أكثر من جهاز بالاسم «%s»" % self.opened_device_name
            partial = [
                (i, n) for i, n in devices
                if wanted_name in self._norm_device(n) or self._norm_device(n) in wanted_name
            ]
            if len(partial) == 1:
                return partial[0], ""
            if len(partial) > 1:
                return None, "أكثر من جهاز يشبه «%s»" % self.opened_device_name
        return None, "لا جهاز في ويندوز يطابق «%s»" % (self.opened_device_name or "؟")

    def _verify_device_identity(self, backend, chosen):
        """يتأكد أن الجهاز المقصود ما زال موجوداً بنفس المعرّف قبل أي كتابة."""
        device_id, name = chosen
        try:
            current = backend.devices() or []
        except Exception as exc:
            return False, "تعذر التحقق من هوية الجهاز: %s" % exc
        ids = {str(item[0]).strip() for item in current}
        if str(device_id).strip() not in ids:
            return False, "الجهاز «%s» لم يعد موجوداً" % name
        return True, ""

    def _device_fallback(self, target, unmute):
        """لا جلسة للبرنامج: يضبط مستوى الجهاز المختار نفسه ويقول ذلك.

        ويندوز لا يعطي جلسة صوت لكل عملية على كل جهاز، وعلى جهاز فيه
        Voicemeeter وVB-Cable قد توجد عشرات الجلسات ولا واحدة منها لنا.
        الصمت عندها أسوأ من ضبط مستوى الجهاز: الصوت يصل، ويُعلن أن هذا
        مستوى الجهاز لا جلسة البرنامج.
        """
        try:
            import devicevolume
        except Exception as exc:
            self.log("السقوط إلى مستوى الجهاز غير متاح: %s" % exc)
            return False
        try:
            backend = devicevolume.DeviceVolume(log=self.log)
        except Exception as exc:
            self.log("تعذر إنشاء تحكم مستوى الجهاز: %s" % exc)
            return False
        if not getattr(backend, "available", False):
            self.log("مستوى الجهاز غير متاح: %s" % (getattr(backend, "reason", "") or "بلا سبب"))
            return False
        try:
            devices = backend.devices() or []
        except Exception as exc:
            self.log("تعذر قراءة أجهزة الإخراج للسقوط: %s" % exc)
            return False
        if not devices:
            self.log("لا جهاز إخراج لضبط مستواه")
            return False
        chosen, why = self._match_opened_device(devices)
        if chosen is None:
            if not (self.opened_device_name or self.opened_device_id):
                # الجهاز لم يُعلن بعد: ننتظر ولا نلمس أي جهاز آخر.
                self.deferred = True
                self.reason = VOLUME_WAITING
                self.last_attempt = {
                    "ok": False,
                    "level": max(0, min(100, int(round(target * 100)))),
                    "read_back": None,
                    "attempt": self.attempts,
                    "reason": VOLUME_WAITING,
                    "device": "",
                    "session": "device",
                }
                if not self._defer_logged:
                    self._defer_logged = True
                    self.log("الصوت: لا جلسة للبرنامج بعد، بانتظار جهاز التشغيل لأضبطه")
                return False
            self.available = False
            self.device_fallback = False
            self.reason = why
            self.last_attempt = {
                "ok": False,
                "level": max(0, min(100, int(round(target * 100)))),
                "read_back": None,
                "attempt": self.attempts,
                "reason": why,
                "device": "",
                "session": "device",
            }
            self.log(
                "الصوت: لا جلسة للبرنامج، ولم أطابق جهاز التشغيل (%s) فلم أضبط مستوى أي جهاز"
                % why
            )
            return False
        verified, verify_reason = self._verify_device_identity(backend, chosen)
        if not verified:
            self.available = False
            self.device_fallback = False
            self.reason = verify_reason
            self.last_attempt = {
                "ok": False,
                "level": max(0, min(100, int(round(target * 100)))),
                "read_back": None,
                "attempt": self.attempts,
                "reason": verify_reason,
                "device": chosen[1],
                "session": "device",
            }
            self.log(
                "الصوت: لم أتحقق من هوية جهاز التشغيل (%s) فلم أضبط مستوى أي جهاز"
                % verify_reason
            )
            return False
        percent = max(0, min(100, int(round(target * 100))))
        ok, actual, reason = backend.set_level(chosen[0], percent)
        if not ok:
            self.log("مستوى الجهاز «%s» لم يقبل الضبط إلى %d%%: %s"
                     % (chosen[1], percent, reason or "بلا سبب"))
            return False
        self.available = True
        self.device_fallback = True
        self.device_fallback_name = chosen[1]
        self.reason = ""
        self.session_level = int(actual if actual is not None else percent)
        self.session_device = chosen[1]
        self.session_pid = None
        self._session_device = chosen[1]
        if unmute:
            self.muted = False
        self.last_result = "مستوى الجهاز «%s»: طُلب %d%% فقرأ ويندوز %d%%" % (
            chosen[1], percent, self.session_level)
        self.last_attempt = {
            "ok": True, "level": percent, "read_back": self.session_level,
            "attempt": 1, "reason": "", "device": chosen[1], "session": "device",
        }
        self.log("الصوت: لا جلسة للبرنامج، ضبطت مستوى الجهاز «%s» إلى %d%% (قراءة %d%%)"
                 % (chosen[1], percent, self.session_level))
        return True

    def ensure(self, seconds=2.0):
        """يضبط الصوت الآن، وينتظر ظهور الجلسة إن لم تكن ظهرت بعد."""
        deadline = time.time() + max(0.0, seconds)
        while True:
            if self.apply():
                return True
            if time.time() >= deadline:
                return False
            time.sleep(0.2)

    def set(self, percent):
        self.level = max(0, min(100, int(percent)))
        return self.apply()

    def get(self):
        return self.level

    # ---------------- التشخيص ----------------

    def scan(self):
        """لقطة كاملة: كل جهاز إخراج، وكل جلسة عليه، ومستواها."""
        self._enumerate(collect=True)
        return self.scan_data

    def describe(self):
        """تقرير قصير يُقرأ بصوت NVDA عند طلب تشخيص الصوت."""
        if not sys.platform.startswith("win"):
            return "تشخيص الصوت: هذا النظام ليس ويندوز."
        parts = []
        ok, version, error, _path = import_probe()
        if ok:
            parts.append("مكتبة pycaw مثبتة، الإصدار %s" % version)
        else:
            parts.append("مكتبة pycaw غير مثبتة أو لا تُستورد: %s" % error)
        parts.append("جلسات مقروءة: %d على %d جهاز" % (self.sessions_seen, self.devices_seen))
        if self.available:
            self._read_state()
            shown = "؟" if self.session_level is None else str(self.session_level)
            parts.append(
                "جلسة البرنامج موجودة على %s، ومستواها في ويندوز الآن %s بالمئة%s"
                % (
                    self._session_device or "جهاز غير معروف",
                    shown,
                    "، ومكتومة" if self.muted else "",
                )
            )
        else:
            parts.append("لا جلسة للبرنامج: %s" % (self.reason or "بلا سبب مسجل"))
        if self.last_result:
            parts.append("آخر ضبط: %s" % self.last_result)
        elif self.last_attempt:
            parts.append("آخر محاولة فشلت: %s" % (self.last_attempt.get("reason") or "بلا سبب"))
        return " | ".join(parts)


# ---------------- ملف التشخيص ----------------


def diagnostics_text(volume, device_backend=None, note="", scan=True):
    """نص ملف التشخيص: البيئة، والمكتبة، وكل جهاز، وكل جلسة، وآخر ضبط."""
    import platform

    lines = []
    lines.append("راديو التنين — تشخيص الصوت")
    lines.append("الوقت: %s" % time.strftime("%Y-%m-%d %H:%M:%S"))
    if note:
        lines.append("المناسبة: %s" % note)
    lines.append("")

    lines.append("— البيئة —")
    lines.append("مترجم بايثون: %s" % sys.executable)
    lines.append(
        "إصدار بايثون: %s (%d بت)"
        % (platform.python_version(), 64 if sys.maxsize > 2 ** 32 else 32)
    )
    lines.append("النظام: %s" % platform.platform())
    lines.append("معرّف العملية: %d" % os.getpid())
    try:
        lines.append("مجلد البرنامج: %s" % os.path.dirname(os.path.abspath(sys.argv[0] or ".")))
    except Exception:
        pass
    ok, version, error, path = import_probe()
    if ok:
        lines.append("pycaw: مثبتة، الإصدار %s" % version)
        if path:
            lines.append("مسار pycaw: %s" % path)
    else:
        lines.append("pycaw: غير مثبتة أو لا تُستورد — %s" % error)
    for name in ("comtypes", "psutil"):
        try:
            module = __import__(name)
            lines.append("%s: %s" % (name, getattr(module, "__version__", "مثبتة")))
        except Exception as exc:
            lines.append("%s: غير متاحة — %s" % (name, exc))
    lines.append("")

    lines.append("— حالة التحكم (مقروءة الآن) —")
    if ok and getattr(volume, "_AudioUtilities", None) is None:
        # المكتبة موجودة لكن الكائن بُني قبل تثبيتها: نصلح الحالة قبل الوصف.
        try:
            volume.reconnect_import()
            volume.refresh()
        except Exception:
            pass
    lines.append("مسار الصوت متاح: %s" % ("نعم" if getattr(volume, "available", False) else "لا"))
    if getattr(volume, "reason", ""):
        lines.append("السبب: %s" % volume.reason)
    lines.append("المستوى المطلوب من المستخدم: %s%%" % getattr(volume, "level", "؟"))
    if getattr(volume, "session_level", None) is not None:
        lines.append("مستوى الجلسة في ويندوز: %d%%" % volume.session_level)
    else:
        lines.append("مستوى الجلسة في ويندوز: غير مقروء")
    if getattr(volume, "muted", None) is not None:
        lines.append("الجلسة مكتومة: %s" % ("نعم" if volume.muted else "لا"))
    if getattr(volume, "_session_id", ""):
        lines.append("جلسة مختارة: pid=%s على %s، معرّف %s"
                     % (getattr(volume, "session_pid", "؟"),
                        getattr(volume, "session_device", "") or "؟", volume._session_id))
    lines.append("آخر ضبط ناجح: %s" % (getattr(volume, "last_result", "") or "لا يوجد بعد"))
    attempt = getattr(volume, "last_attempt", {}) or {}
    if attempt:
        lines.append(
            "آخر محاولة: طلب %s%%، قراءة بعدها %s%%، نجاح=%s، المحاولة رقم %s، السبب=%s"
            % (
                attempt.get("level"),
                attempt.get("read_back"),
                "نعم" if attempt.get("ok") else "لا",
                attempt.get("attempt"),
                attempt.get("reason") or "بلا سبب",
            )
        )
    lines.append("")

    lines.append("— أجهزة الإخراج والجلسات —")
    if not scan:
        lines.append("تُقرأ الأجهزة والجلسات عند طلب التشخيص أو عند أي فشل في الصوت.")
    elif getattr(volume, "_AudioUtilities", None) is None:
        lines.append("لا يمكن قراءة الأجهزة: pycaw غير متاحة.")
    else:
        try:
            scanned = volume.scan()
        except Exception as exc:
            scanned = []
            lines.append("تعذر مسح الأجهزة: %s" % explain(exc))
        if not scanned:
            lines.append("لم أقرأ أي جهاز إخراج.")
        for index, device in enumerate(scanned, 1):
            parts = [device.get("name") or "جهاز بلا اسم"]
            if device.get("state") is not None:
                parts.append("الحالة: %s" % device["state"])
            if device.get("endpoint") is not None:
                parts.append("مستوى الجهاز: %d%%" % device["endpoint"])
                parts.append("مكتوم: %s" % device.get("endpoint_muted"))
            elif device.get("endpoint_error"):
                parts.append("مستوى الجهاز: %s" % device["endpoint_error"])
            lines.append("[%d] %s" % (index, " | ".join(parts)))
            if device.get("endpoint_error"):
                lines.append("    قراءة مستوى الجهاز تعذرت: %s" % device["endpoint_error"])
            if device.get("id"):
                lines.append("    المعرّف: %s" % device["id"])
            sessions = device.get("sessions") or []
            if not sessions:
                lines.append("    لا جلسات على هذا الجهاز")
            for session in sessions:
                lines.append(
                    "    - pid=%s (%s) مستوى=%s مكتوم=%s حالة=%s%s"
                    % (
                        session.get("pid"),
                        session.get("process") or "؟",
                        "%s%%" % session["level"] if session.get("level") is not None else "غير مقروء",
                        session.get("muted"),
                        session.get("state"),
                        "  ← جلسة البرنامج" if session.get("matched") else "",
                    )
                )
                if session.get("level_error"):
                    lines.append("      تعذرت قراءة مستواها: %s" % session["level_error"])
                if session.get("ident"):
                    lines.append("      %s" % session["ident"])
        for note_line in volume.scan_notes:
            lines.append("ملاحظة: %s" % note_line)
    lines.append("")

    if device_backend is not None:
        lines.append("— مستوى الأجهزة (نافذة مستوى الأجهزة) —")
        try:
            lines.append(device_backend.describe())
        except Exception as exc:
            lines.append("تعذر وصف الأجهزة: %s" % explain(exc))
        lines.append("")

    lines.append("— نهاية التشخيص —")
    return "\n".join(lines) + "\n"


def write_diagnostics(path, volume, device_backend=None, note="", scan=True):
    """يكتب ملف التشخيص ويُعيد مساره. يرفع الاستثناء إن تعذر الكتابة."""
    text = diagnostics_text(volume, device_backend, note, scan)
    folder = os.path.dirname(path)
    if folder:
        try:
            os.makedirs(folder, exist_ok=True)
        except Exception:
            pass
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(temporary, path)
    return path
