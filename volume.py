# -*- coding: utf-8 -*-
"""مستوى صوت البرنامج عبر Windows Core Audio (pycaw).

لا يمسّ عيّنات الصوت ولا يعالجها: يضبط جلسة الصوت الخاصة بالبرنامج في ويندوز،
وهي نفس الجلسة التي يظهرها خلاط الصوت في النظام.

ثلاثة أشياء يتولاها هذا الملف، وكلها كانت ناقصة في النسخة الأولى:
1. يبحث عن الجلسة في كل أجهزة الإخراج، لا في الجهاز الافتراضي وحده.
   pycaw's GetAllSessions() covers the default device only, so when the app
   plays to a device the user picked with Ctrl+O, the session was invisible.
2. يعيد البحث عن الجلسة قبل كل ضبط، لأن ويندوز ينشئ جلسة جديدة كلما
   بدأ البث من جديد، والواجهة القديمة تصبح ميتة وتقبل الأوامر بلا أثر.
3. يقرأ المستوى بعد ضبطه ويتحقق أنه وصل فعلاً، ويرفع كتم الجلسة إن كانت
   مكتومة، ويقول بالعربية سبب الفشل بدل أن يفشل بهدوء.
"""

import os
import sys
import time


class VolumeControl:
    def __init__(self, log):
        self.log = log
        self.available = False
        self.level = 100
        self.reason = ""
        self.last_result = ""
        self.pycaw_version = ""
        self.sessions_seen = 0
        self.devices_seen = 0
        self.muted = None
        self.session_level = None
        self._pid = os.getpid()
        self._ctl = None
        self._session_id = ""
        self._AudioUtilities = None
        self._AudioSession = None
        self._IAudioSessionControl2 = None
        if not sys.platform.startswith("win"):
            self.reason = "النظام ليس ويندوز"
            return
        try:
            import pycaw
            from pycaw.pycaw import AudioUtilities
            from pycaw.utils import AudioSession
            from pycaw.api.audiopolicy import IAudioSessionControl2

            self._AudioUtilities = AudioUtilities
            self._AudioSession = AudioSession
            self._IAudioSessionControl2 = IAudioSessionControl2
            self.pycaw_version = str(getattr(pycaw, "__version__", "") or "")
        except Exception as exc:
            self.reason = "مكتبة pycaw غير مثبتة أو لا تُستورد: %s" % exc
            self.log("التحكم بالصوت غير متاح: %s" % exc)
            return
        self.refresh()

    # ---------------- البحث عن الجلسة ----------------

    def _collect_from_default(self, found, seen):
        try:
            sessions = self._AudioUtilities.GetAllSessions()
        except Exception as exc:
            self.log("تعذر قراءة جلسات الجهاز الافتراضي: %s" % exc)
            self.reason = "تعذر قراءة جلسات الصوت: %s" % exc
            return
        for sess in sessions:
            self.sessions_seen += 1
            try:
                if sess.ProcessId != self._pid:
                    continue
            except Exception:
                continue
            ident = ""
            try:
                ident = str(sess.InstanceIdentifier)
            except Exception:
                ident = "pid-%d" % self._pid
            if ident in seen:
                continue
            seen.add(ident)
            found.append(sess)

    def _collect_from_devices(self, found, seen):
        try:
            devices = self._AudioUtilities.GetAllDevices()
        except Exception as exc:
            self.log("تعذر قراءة أجهزة الإخراج: %s" % exc)
            return
        for device in devices:
            self.devices_seen += 1
            try:
                manager = device.AudioSessionManager
                if manager is None:
                    continue
                enumerator = manager.GetSessionEnumerator()
                count = enumerator.GetCount()
            except Exception as exc:
                self.log("تعذر قراءة جلسات أحد الأجهزة: %s" % exc)
                continue
            for index in range(count):
                try:
                    ctl = enumerator.GetSession(index)
                    if ctl is None:
                        continue
                    ctl2 = ctl.QueryInterface(self._IAudioSessionControl2)
                    if ctl2 is None:
                        continue
                    sess = self._AudioSession(ctl2)
                    if sess.ProcessId != self._pid:
                        continue
                    ident = str(sess.InstanceIdentifier)
                except Exception:
                    continue
                if ident in seen:
                    continue
                seen.add(ident)
                found.append(sess)

    def _own_sessions(self):
        """كل جلسات هذا البرنامج على كل أجهزة الإخراج، النشطة أولاً."""
        found = []
        seen = set()
        self.sessions_seen = 0
        self.devices_seen = 0
        self._collect_from_default(found, seen)
        self._collect_from_devices(found, seen)
        active = []
        other = []
        for sess in found:
            try:
                state = int(sess.State)
            except Exception:
                state = -1
            (active if state == 1 else other).append(sess)
        return active + other

    def _adopt(self, sessions):
        """يختار جلسة ويعيد واجهة الصوت الخاصة بها."""
        for sess in sessions:
            try:
                ctl = sess.SimpleAudioVolume
            except Exception as exc:
                self.log("جلسة بلا واجهة صوت: %s" % exc)
                continue
            if ctl is None:
                continue
            try:
                self._session_id = str(sess.InstanceIdentifier)
            except Exception:
                self._session_id = ""
            return ctl
        return None

    def refresh(self):
        """يعيد البحث عن جلسة البرنامج. تُستدعى بعد بدء التشغيل وتغيير الجهاز."""
        if self._AudioUtilities is None:
            self.available = False
            return False
        ctl = self._adopt(self._own_sessions())
        self._ctl = ctl
        self.available = ctl is not None
        if not self.available:
            if self.reason == "" or self.reason.startswith("لم أجد"):
                self.reason = "لم أجد جلسة صوت للبرنامج (%d جلسة على %d جهاز)" % (
                    self.sessions_seen,
                    self.devices_seen,
                )
            return False
        self.reason = ""
        self._read_state()
        return True

    def _read_state(self):
        """يقرأ مستوى الجلسة الحالي للمعلومة فقط، ولا يمسّ self.level.

        الخلط بينهما كان عطلاً حقيقياً: كل ضبط يمرّ بـ refresh فيقرأ مستوى
        الجلسة الحالي (100%) ويكتبه فوق المستوى المطلوب، فيُضبط الصوت على
        100% مهما حرّك المستخدم المنزلق، فلا يسمع أي تغيير.
        """
        try:
            self.session_level = int(round(self._ctl.GetMasterVolume() * 100))
        except Exception as exc:
            self.session_level = None
            self.log("تعذر قراءة مستوى الصوت: %s" % exc)
        try:
            self.muted = bool(self._ctl.GetMute())
        except Exception:
            self.muted = None

    # ---------------- الضبط ----------------

    def _write(self, target, unmute):
        self._ctl.SetMasterVolume(target, None)
        if unmute:
            self._ctl.SetMute(False, None)
        got = float(self._ctl.GetMasterVolume())
        if abs(got - target) > 0.02:
            raise IOError("القراءة بعد الضبط %d%% والمطلوب %d%%" % (round(got * 100), round(target * 100)))
        return got

    def apply(self):
        if self._ctl is None and not self.refresh():
            return False
        target = max(0.0, min(1.0, self.level / 100.0))
        unmute = self.level > 0
        try:
            got = self._write(target, unmute)
        except Exception as exc:
            first = exc
            # الجلسة غالباً صارت ميتة (بث جديد = جلسة جديدة): ابحث مرة أخرى.
            self._ctl = self._adopt(self._own_sessions())
            if self._ctl is None:
                self.available = False
                self.reason = "تعذر ضبط مستوى الصوت: %s" % first
                self.log("تعذر ضبط مستوى الصوت: %s" % first)
                return False
            try:
                got = self._write(target, unmute)
            except Exception as exc2:
                self.available = False
                self.reason = "تعذر ضبط مستوى الصوت: %s" % exc2
                self.log("تعذر ضبط مستوى الصوت: %s" % exc2)
                return False
        self.available = True
        self.reason = ""
        self.muted = False if unmute else self.muted
        self.last_result = "ضُبط %d%% والقراءة بعدها %d%%" % (
            self.level,
            int(round(got * 100)),
        )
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

    def describe(self):
        """تقرير قصير يُقرأ بصوت NVDA عند طلب تشخيص الصوت."""
        lines = []
        if not sys.platform.startswith("win"):
            return "تشخيص الصوت: هذا النظام ليس ويندوز."
        lines.append("pycaw: %s" % (self.pycaw_version or "غير مثبتة"))
        lines.append("جلسات مقروءة: %d على %d جهاز" % (self.sessions_seen, self.devices_seen))
        if self.available:
            self._read_state()
            shown = "؟" if self.session_level is None else str(self.session_level)
            lines.append("جلسة البرنامج موجودة، مستواها في ويندوز الآن %s بالمئة%s" % (
                shown,
                "، ومكتومة" if self.muted else "",
            ))
            if self._session_id:
                lines.append("معرّف الجلسة: %s" % self._session_id[-12:])
        else:
            lines.append("لا جلسة للبرنامج: %s" % (self.reason or "بلا سبب مسجل"))
        if self.last_result:
            lines.append("آخر ضبط: %s" % self.last_result)
        return " | ".join(lines)
