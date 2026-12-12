# -*- coding: utf-8 -*-
"""مستوى كل جهاز إخراج على حدة، عبر Windows Core Audio (pycaw).

هذا مختلف عن منزلق البرنامج في النافذة الرئيسية:
- منزلق البرنامج يضبط جلسة هذا البرنامج وحدها (صوته هو، على أي جهاز).
- منزلق الجهاز هنا يضبط مستوى الجهاز نفسه في ويندوز، أي كل ما يُسمع منه.
الصوت الذي يصل الأذن = صوت البرنامج × مستوى الجهاز، فرفع أحدهما لا يلغي الآخر.

كل ضبط يُقرأ مرتجعه من ويندوز، ولا يُعدّ ناجحاً إلا إذا وصل.
"""

import sys


class DeviceVolume:
    def __init__(self, log):
        self.log = log
        self.available = False
        self.reason = ""
        self.pycaw_version = ""
        self._AudioUtilities = None
        self._render_flow = 0
        self.last_raw_count = 0
        if not sys.platform.startswith("win"):
            self.reason = "النظام ليس ويندوز"
            return
        try:
            import pycaw
            from pycaw.pycaw import AudioUtilities

            self._AudioUtilities = AudioUtilities
            self.pycaw_version = str(getattr(pycaw, "__version__", "") or "")
        except Exception as exc:
            self.reason = "مكتبة pycaw غير مثبتة أو لا تُستورد: %s" % exc
            self.log("مستوى الأجهزة غير متاح: %s" % exc)
            return
        self.available = True

    # ---------------- الأجهزة ----------------

    def devices(self):
        """[(معرّف الجهاز، اسمه)] لأجهزة الإخراج النشطة فقط.

        على جهاز فيه Voicemeeter وVB-Cable توجد أجهزة كثيرة، بعضها معطّل أو غير
        موصول. الفحص القديم أرجع صفراً على جهازه، فنتدرّج: أجهزة الإخراج وحدها،
        فإن جاءت فارغة أخذنا كل الأجهزة ورشّحناها باتجاه البيانات.
        """
        if self._AudioUtilities is None:
            return []
        raw = []
        every_flow = False
        for kwargs in ({"data_flow": self._render_flow}, {}):
            try:
                raw = list(self._AudioUtilities.GetAllDevices(**kwargs) or [])
            except TypeError:
                try:
                    raw = list(self._AudioUtilities.GetAllDevices() or [])
                except Exception as exc:
                    self.reason = "تعذر قراءة أجهزة الإخراج: %s" % exc
                    self.log(self.reason)
                    raw = []
            except Exception as exc:
                self.reason = "تعذر قراءة أجهزة الإخراج: %s" % exc
                self.log(self.reason)
                raw = []
            if raw:
                every_flow = not kwargs
                break
        self.last_raw_count = len(raw)
        found = []
        for device in raw:
            state = getattr(device, "state", None)
            try:
                value = int(getattr(state, "value", state))
            except Exception:
                value = None
            if value is not None and value != 1:
                continue
            if every_flow and not self._is_render(device):
                continue
            try:
                ident = device.id
            except Exception:
                continue
            try:
                name = str(device.FriendlyName or "جهاز بلا اسم")
            except Exception:
                name = "جهاز بلا اسم"
            found.append((ident, name))
        if not found:
            self.reason = "لا يوجد جهاز إخراج نشط (%d جهازاً مقروءاً)" % len(raw)
        else:
            self.reason = ""
        return found

    def render_endpoints(self):
        """[(المعرّف، الاسم، الحالة)] لكل أجهزة الإخراج، بما فيها المعطّلة.

        الجهاز المعطّل لا يُخفى: المستخدم يرى أنه موجود ومعطّل، فيفهم لماذا لا
        يخرج منه صوت، بدل أن يظن أن البرنامج تجاهله.
        """
        if self._AudioUtilities is None:
            return []
        states = {1: "نشط", 2: "معطّل", 4: "غير موصول", 8: "مفصول"}
        found = []
        try:
            raw = list(self._AudioUtilities.GetAllDevices(data_flow=self._render_flow) or [])
        except Exception:
            try:
                raw = list(self._AudioUtilities.GetAllDevices() or [])
            except Exception:
                return []
        for device in raw:
            try:
                ident = device.id
            except Exception:
                continue
            try:
                name = str(device.FriendlyName or "جهاز بلا اسم")
            except Exception:
                name = "جهاز بلا اسم"
            state = getattr(device, "state", None)
            try:
                value = int(getattr(state, "value", state))
            except Exception:
                value = 1
            found.append((ident, name, states.get(value, "حالة %s" % value)))
        return found

    @staticmethod
    def _is_render(device):
        try:
            from pycaw.pycaw import AudioUtilities

            return int(AudioUtilities.GetEndpointDataFlow(device.id, 1)) == 0
        except Exception:
            return True

    # ---------------- القراءة والضبط ----------------

    @property
    def import_ok(self):
        """هل مكتبة pycaw موجودة وقابلة للاستيراد في هذا المفسّر؟"""
        return self._AudioUtilities is not None

    def _endpoint(self, device_id):
        if self._AudioUtilities is None:
            return None
        try:
            devices = self._AudioUtilities.GetAllDevices(data_flow=self._render_flow)
        except TypeError:
            devices = self._AudioUtilities.GetAllDevices()
        for device in devices or []:
            try:
                if device.id == device_id:
                    return device.EndpointVolume
            except Exception:
                continue
        return None

    def get_level(self, device_id):
        """مستوى الجهاز 0-100، أو None إن تعذرت القراءة."""
        volume = self._endpoint(device_id)
        if volume is None:
            self.reason = "تعذر إيجاد الجهاز"
            return None
        try:
            return int(round(volume.GetMasterVolumeLevelScalar() * 100))
        except Exception as exc:
            self.reason = "تعذر قراءة مستوى الجهاز: %s" % exc
            return None

    def is_muted(self, device_id):
        volume = self._endpoint(device_id)
        if volume is None:
            return None
        try:
            return bool(volume.GetMute())
        except Exception:
            return None

    def set_level(self, device_id, percent):
        """يضبط ويقرأ مرتجعه. يعيد (نجاح، المستوى الفعلي، سبب الفشل).

        يعيد المحاولة مرة واحدة بواجهة جديدة: الواجهة القديمة تبقى تقبل
        الأوامر بعد أن يتغيّر الجهاز أو تُعاد تهيئته، فيبدو الضبط ناجحاً وهو بلا أثر.
        """
        target = max(0.0, min(1.0, int(percent) / 100.0))
        reason = ""
        actual = None
        for attempt in (1, 2):
            volume = self._endpoint(device_id)
            if volume is None:
                reason = "تعذر إيجاد الجهاز"
                continue
            try:
                volume.SetMasterVolumeLevelScalar(target, None)
                if percent > 0:
                    volume.SetMute(False, None)
            except Exception as exc:
                reason = "تعذر ضبط مستوى الجهاز: %s" % exc
                self.log(reason)
                continue
            try:
                actual = int(round(volume.GetMasterVolumeLevelScalar() * 100))
            except Exception as exc:
                reason = "تعذر قراءة المستوى بعد الضبط: %s" % exc
                self.log(reason)
                continue
            if abs(actual - int(percent)) > 2:
                reason = "القراءة بعد الضبط %d%% والمطلوب %d%%" % (actual, int(percent))
                self.log("%s (محاولة %d)" % (reason, attempt))
                continue
            return True, actual, ""
        return False, actual, reason

    def describe(self):
        if not self.available:
            return "مستوى الأجهزة: %s" % (self.reason or "غير متاح")
        items = self.devices()
        if not items:
            return "مستوى الأجهزة: %s" % (self.reason or "لا أجهزة")
        parts = []
        for ident, name in items:
            level = self.get_level(ident)
            parts.append("%s: %s" % (name, ("؟" if level is None else "%d%%" % level)))
        return "أجهزة الإخراج (%d): %s" % (len(items), "، ".join(parts))
