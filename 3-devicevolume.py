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
        """[(معرّف الجهاز، اسمه)] لأجهزة الإخراج النشطة فقط."""
        if self._AudioUtilities is None:
            return []
        raw = None
        try:
            raw = self._AudioUtilities.GetAllDevices(data_flow=self._render_flow)
        except TypeError:
            try:
                raw = self._AudioUtilities.GetAllDevices()
            except Exception as exc:
                self.reason = "تعذر قراءة أجهزة الإخراج: %s" % exc
                self.log(self.reason)
                return []
        except Exception as exc:
            self.reason = "تعذر قراءة أجهزة الإخراج: %s" % exc
            self.log(self.reason)
            return []
        found = []
        for device in raw or []:
            try:
                state = device.state
                active = getattr(state, "value", state)
                if int(active) != 1:
                    continue
            except Exception:
                pass
            try:
                name = device.FriendlyName or "جهاز بلا اسم"
            except Exception:
                name = "جهاز بلا اسم"
            try:
                ident = device.id
            except Exception:
                continue
            found.append((ident, str(name)))
        if not found:
            self.reason = "لا يوجد جهاز إخراج نشط"
        return found

    # ---------------- القراءة والضبط ----------------

    def _endpoint(self, device_id):
        if self._AudioUtilities is None:
            return None
        for device in self._AudioUtilities.GetAllDevices(data_flow=self._render_flow) or []:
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
        """يضبط ويقرأ مرتجعه. يعيد (نجاح، المستوى الفعلي، سبب الفشل)."""
        volume = self._endpoint(device_id)
        if volume is None:
            return False, None, "تعذر إيجاد الجهاز"
        target = max(0.0, min(1.0, int(percent) / 100.0))
        try:
            volume.SetMasterVolumeLevelScalar(target, None)
            if percent > 0:
                volume.SetMute(False, None)
        except Exception as exc:
            return False, None, "تعذر ضبط مستوى الجهاز: %s" % exc
        try:
            actual = int(round(volume.GetMasterVolumeLevelScalar() * 100))
        except Exception as exc:
            return False, None, "تعذر قراءة المستوى بعد الضبط: %s" % exc
        if abs(actual - int(percent)) > 2:
            return False, actual, "القراءة بعد الضبط %d%% والمطلوب %d%%" % (actual, int(percent))
        return True, actual, ""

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
