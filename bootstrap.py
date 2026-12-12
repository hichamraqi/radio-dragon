#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""نقطة تشغيل راديو التنين.

هذا الملف صغير ومقصود: يسجّل أي عطل قبل تحميل PyQt5، ثم يحمّل الكود من
مجلد appcode. الكود وحده هو ما يتغيّر بين الإصدارات، فالتحديث صغير.
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def appcode_candidates():
    if getattr(sys, "frozen", False):
        base = os.path.dirname(os.path.abspath(sys.executable))
        return [
            os.path.join(base, "_internal", "appcode"),
            os.path.join(base, "appcode"),
        ]
    return [os.path.join(HERE, "app"), HERE]


def find_appcode():
    for path in appcode_candidates():
        if os.path.isfile(os.path.join(path, "appinfo.py")):
            return path
    return None


def main():
    code_dir = find_appcode()
    if code_dir is None:
        # لا يمكن حتى استيراد مسجّل الأعطال؛ رسالة ويندوز مباشرة.
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(
                None,
                "لم أجد ملفات البرنامج بجانب الملف التنفيذي.\n"
                "فك ضغط الحزمة كاملة في مجلد واحد ثم شغّل RadioDragon.exe منه.",
                "راديو التنين",
                0x10,
            )
        except Exception:
            pass
        return 2

    sys.path.insert(0, code_dir)
    try:
        import crashlog
    except Exception:
        crashlog = None

    if crashlog is not None:
        crashlog.install()

    try:
        import radio_dragon

        return radio_dragon.main()
    except SystemExit:
        raise
    except BaseException:
        exc_type, exc_value, exc_tb = sys.exc_info()
        if crashlog is not None:
            body = crashlog.format_exc(exc_type, exc_value, exc_tb)
            paths = crashlog.write_crash("startup failure", body)
            tail = "\n".join(body.strip().splitlines()[-14:])
            where = ("\n\nملف السجل:\n" + "\n".join(paths)) if paths else ""
            crashlog.show_message(
                "تعذر تشغيل راديو التنين",
                "توقف البرنامج عند التشغيل. انسخ هذه الرسالة وأرسلها للمطوّر:\n\n"
                + tail
                + where,
            )
        raise


if __name__ == "__main__":
    sys.exit(main())
