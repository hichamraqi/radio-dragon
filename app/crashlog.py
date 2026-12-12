# -*- coding: utf-8 -*-
"""كتابة أي عطل في ملف نصّي يسهل على المستخدم إرساله، وإظهاره في رسالة.

يُستدعى هذا الملف قبل استيراد PyQt5، فلا يعتمد على أي مكتبة خارجية.
"""

import os
import platform
import sys
import time
import traceback

APP_ID = "RadioDragon"
MAX_LOG_BYTES = 512 * 1024


def exe_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(os.path.dirname(__file__)))


def appdata_dir():
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    path = os.path.join(base, APP_ID)
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        pass
    return path


def log_paths():
    """ملف العطل بجانب البرنامج (محمول) وملف في AppData. الأول قد يفشل."""
    return [
        os.path.join(exe_dir(), "RadioDragon-crash.log"),
        os.path.join(appdata_dir(), "crash.log"),
    ]


def faulthandler_path():
    """ملف الأعطال القوية (access violation) وحده.

    فتح ملف العطل العادي مسبقاً لتفعيل faulthandler كان يُنشئ ملف عطل فارغاً
    عند كل إقلاع سليم، فيبدو كأن البرنامج انهار وهو سليم. هنا ملف منفصل:
    ملفا العطل لا يُنشآن إلا عند عطل حقيقي.
    """
    return os.path.join(appdata_dir(), "faulthandler.log")


def _trim(path):
    try:
        if os.path.getsize(path) > MAX_LOG_BYTES:
            with open(path, "rb") as fh:
                fh.seek(-MAX_LOG_BYTES // 2, os.SEEK_END)
                tail = fh.read()
            with open(path, "wb") as fh:
                fh.write(b"... (trimmed) ...\n")
                fh.write(tail)
    except Exception:
        pass


def environment_lines():
    lines = []
    try:
        lines.append("time: %s" % time.strftime("%Y-%m-%d %H:%M:%S"))
        lines.append("app: %s" % APP_ID)
        lines.append("frozen: %s" % bool(getattr(sys, "frozen", False)))
        lines.append("executable: %s" % sys.executable)
        lines.append("argv: %r" % (sys.argv,))
        lines.append("cwd: %s" % os.getcwd())
        lines.append("python: %s" % sys.version.replace("\n", " "))
        lines.append("platform: %s" % platform.platform())
        lines.append("machine: %s" % platform.machine())
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            lines.append("_MEIPASS: %s" % meipass)
        lines.append("QT_QPA_PLATFORM: %s" % os.environ.get("QT_QPA_PLATFORM", ""))
    except Exception:
        pass
    return lines


def write_crash(title, body):
    """يكتب العطل في كل ملف ممكن، ويعيد قائمة الملفات التي نجح الكتابة فيها."""
    text = "\n".join(
        ["=" * 60, title] + environment_lines() + ["-" * 60, body.rstrip(), ""]
    ) + "\n"
    written = []
    for path in log_paths():
        try:
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(text)
            _trim(path)
            written.append(path)
        except Exception:
            continue
    return written


def format_exc(exc_type, exc_value, exc_tb):
    try:
        return "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
    except Exception:
        return "%r" % (exc_value,)


def show_message(title, message):
    """رسالة يقرأها NVDA. تستخدم نافذة ويندوز الأصلية حتى لو تعطّلت Qt."""
    text = message.strip()
    if len(text) > 3000:
        text = text[:3000] + "\n..."
    try:
        import ctypes

        MB_ICONERROR = 0x10
        MB_TOPMOST = 0x40000
        ctypes.windll.user32.MessageBoxW(None, text, title, MB_ICONERROR | MB_TOPMOST)
        return True
    except Exception:
        pass
    try:
        sys.stderr.write("%s\n%s\n" % (title, text))
    except Exception:
        pass
    return False


def install():
    """يشغّل تسجيل الأعطال: المآخذ غير الملتقطة والأعطال القوية (faulthandler)."""
    try:
        if sys.stdout is None:
            sys.stdout = open(os.devnull, "w", encoding="utf-8", errors="replace")
        if sys.stderr is None:
            sys.stderr = open(os.devnull, "w", encoding="utf-8", errors="replace")
    except Exception:
        pass
    try:
        import faulthandler

        fh = open(faulthandler_path(), "a", encoding="utf-8")
        faulthandler.enable(file=fh, all_threads=True)
    except Exception:
        pass

    def hook(exc_type, exc_value, exc_tb):
        body = format_exc(exc_type, exc_value, exc_tb)
        paths = write_crash("unhandled exception", body)
        tail = "\n".join(body.strip().splitlines()[-12:])
        where = ("\n\nملف السجل:\n" + "\n".join(paths)) if paths else ""
        show_message(
            "خطأ في راديو التنين",
            "توقف البرنامج بسبب خطأ. انسخ هذه الرسالة وأرسلها للمطوّر:\n\n"
            + tail
            + where,
        )

    sys.excepthook = hook
    try:
        import threading

        def thread_hook(args):
            body = format_exc(args.exc_type, args.exc_value, args.exc_traceback)
            write_crash("unhandled exception in thread %s" % (args.thread.name if args.thread else "?"), body)

        threading.excepthook = thread_hook
    except Exception:
        pass
