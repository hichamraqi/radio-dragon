"""إثبات إعادة التشغيل: مستوى يُضبط في عملية، ثم يُقرأ من ويندوز في عملية ثانية.

يُشغَّل بعملية منفصلة مرتين (tools/proof_levels.sh). الحالة التي يقرأها ويكتبها
الجهاز المزيّف في ملف مستقل عن إعدادات البرنامج: ملف يمثّل ويندوز نفسه.
"""

import json
import os
import sys

RUN = sys.argv[1]
WINDOWS_STATE = os.environ["PROOF_WINDOWS_STATE"]
CONFIG = os.path.join(os.environ["APPDATA"], "RadioDragon", "config.json")

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# كل ما يقرأ sys.platform عند الاستيراد (ssl مثلاً) يُستورد أولاً، ثم نعلن
# ويندوز كما يفعل win_check.py: الجهاز المزيّف يمثّل ويندوز.
import ssl  # noqa: E402,F401
from PyQt5.QtWidgets import QApplication  # noqa: E402

_real_platform = sys.platform


class WinPlatform(str):
    def startswith(self, prefix, *args):
        if prefix == "win":
            return True
        return _real_platform.startswith(prefix, *args)


if not sys.platform.startswith("win"):
    sys.platform = WinPlatform("win32")

import radio_dragon  # noqa: E402


def config_levels():
    try:
        with open(CONFIG, encoding="utf-8") as fh:
            return (json.load(fh) or {}).get("device_levels") or []
    except Exception:
        return []


def windows_level(ident):
    with open(WINDOWS_STATE, encoding="utf-8") as fh:
        return int(round(float(json.load(fh).get(ident, 0.0)) * 100))


app = QApplication.instance() or QApplication([])
window = radio_dragon.RadioWindow()
window.show()
app.processEvents()

if RUN == "1":
    dialog = radio_dragon.DeviceVolumeDialog(
        window, window.device_volume, window.saved_device_levels(),
        window._announce_volume, on_level=window.remember_device_level,
        log=window._engine_log)
    row = None
    for candidate in dialog.rows:
        if candidate.combo.currentText() == "Voicemeeter Input":
            row = candidate
            break
    if row is None:
        dialog.add_row()
        row = dialog.rows[-1]
        index = row.combo.findData("dev-vm")
        row.combo.setCurrentIndex(index)
    row.slider.setValue(37)
    app.processEvents()
    window._save_timer.stop()
    radio_dragon.save_config(window.cfg)
    print("SET device=Voicemeeter Input slider=%d windows=%d%% config=%s"
          % (row.slider.value(), windows_level("dev-vm"), config_levels()))
    dialog.close()
else:
    print("START config=%s windows=%d%%"
          % (config_levels(), windows_level("dev-vm")))
    window.restore_device_levels("إعادة التشغيل")
    readback = radio_dragon.devicevolume_mod.DeviceVolume(log=print).get_level("dev-vm")
    print("READBACK dev-vm=%s%% windows=%d%% untouched-spk=%d%%"
          % (readback, windows_level("dev-vm"), windows_level("dev-spk")))
    print("RESULT", "PASS" if readback == 37 else "FAIL")

window.close()
app.processEvents()
