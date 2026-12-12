# -*- coding: utf-8 -*-
"""مستوى صوت التطبيق عبر Windows Core Audio (pycaw).

لا يمسّ عيّنات الصوت ولا يعالجها: يضبط جلسة الصوت الخاصة بالبرنامج في ويندوز،
وهي نفس الجلسة التي يظهرها خلاط الصوت في النظام.
إن لم تتوفر المكتبة أو لم توجد جلسة بعد، يفشل بهدوء ويُبلّغ مرة واحدة.
"""

import os
import sys


class VolumeControl:
    def __init__(self, log):
        self.log = log
        self.available = False
        self.level = 100
        self.reason = ""
        self._pid = os.getpid()
        self._sessions = []
        self._AudioUtilities = None
        if not sys.platform.startswith("win"):
            self.reason = "النظام ليس ويندوز"
            return
        try:
            from pycaw.pycaw import AudioUtilities
            self._AudioUtilities = AudioUtilities
        except Exception as exc:
            self.reason = "مكتبة pycaw غير مثبتة"
            self.log("التحكم بالصوت غير متاح: %s" % exc)
            return
        self.refresh()

    def _own_sessions(self):
        found = []
        try:
            for session in self._AudioUtilities.GetAllSessions():
                try:
                    if session.Process and session.Process.pid == self._pid:
                        ctl = session.SimpleAudioVolume
                        if ctl is not None:
                            found.append(ctl)
                except Exception:
                    continue
        except Exception as exc:
            self.log("تعذر قراءة جلسات الصوت: %s" % exc)
        if found:
            return found
        try:
            for device in self._AudioUtilities.GetAllDevices():
                try:
                    manager = device.AudioSessionManager
                    if not manager:
                        continue
                    for session in manager.Sessions:
                        try:
                            if session.ProcessId != self._pid:
                                continue
                            ctl = session.SimpleAudioVolume
                            if ctl is not None:
                                found.append(ctl)
                        except Exception:
                            continue
                except Exception:
                    continue
        except Exception as exc:
            self.log("تعذر قراءة أجهزة الصوت للتحكم: %s" % exc)
        return found

    def refresh(self):
        """يعيد البحث عن جلسة البرنامج. تُستدعى بعد بدء التشغيل وتغيير الجهاز."""
        if self._AudioUtilities is None:
            self.available = False
            return False
        self._sessions = self._own_sessions()
        self.available = bool(self._sessions)
        if not self.available:
            self.reason = "لا توجد جلسة صوت بعد"
        else:
            self.reason = ""
            try:
                self.level = int(round(self._sessions[0].GetMasterVolume() * 100))
            except Exception:
                pass
        return self.available

    def apply(self):
        if not self._sessions and not self.refresh():
            return False
        done = False
        for ctl in list(self._sessions):
            try:
                ctl.SetMasterVolume(max(0.0, min(1.0, self.level / 100.0)), None)
                done = True
            except Exception as exc:
                self.log("تعذر ضبط مستوى الصوت: %s" % exc)
        if not done:
            self.available = False
        return done

    def set(self, percent):
        self.level = max(0, min(100, int(percent)))
        return self.apply()

    def get(self):
        return self.level
