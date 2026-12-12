# -*- coding: utf-8 -*-
"""إعداد بيئة راديو التنين: تثبيت المكتبات ثم فحصها.

التشغيل: python setup_env.py            (تثبيت + فحص)
         python setup_env.py --check    (فحص فقط)

مكتبة pycaw هنا ليست كمالاً: هي التي تضبط صوت البرنامج في ويندوز. كانت
غائبة من هذه القائمة في النسخة السابقة، فكان setup.bat يقول «كل شيء سليم»
ومنزلق الصوت لا يعمل.
"""

import os
import platform
import subprocess
import sys

REQUIRED = ("PyQt5", "miniaudio", "pycaw")


def pip_install(args):
    print("> %s -m pip %s" % (os.path.basename(sys.executable), " ".join(args)))
    code = subprocess.call([sys.executable, "-m", "pip"] + args)
    return code == 0


def install():
    print("=" * 60)
    print("راديو التنين — إعداد المكتبات")
    print("=" * 60)
    if sys.version_info < (3, 8):
        print("تحتاج بايثون 3.8 أو أحدث. النسخة الحالية: %s" % platform.python_version())
        return False
    ok = True
    for name in REQUIRED:
        try:
            __import__(name)
            print("موجودة بالفعل: %s" % name)
        except ImportError:
            print("جاري تثبيت %s …" % name)
            if not pip_install(["install", "--upgrade", name]):
                print("فشل التثبيت العادي، سأحاول في مجلد المستخدم…")
                if not pip_install(["install", "--upgrade", "--user", name]):
                    ok = False
    return ok


def pycaw_version():
    """إصدار pycaw كما يُقرأ اليوم، أو نص فارغ إن لم تُستورد."""
    try:
        import pycaw  # noqa: F401
    except Exception as exc:
        print("pycaw: غير متاحة — %s" % exc)
        return ""
    version = str(getattr(pycaw, "__version__", "") or "")
    if not version:
        try:
            from importlib.metadata import version as package_version

            version = package_version("pycaw")
        except Exception:
            version = "مثبتة"
    print("pycaw: %s" % version)
    return version


def check():
    print("=" * 60)
    print("فحص بيئة راديو التنين")
    print("=" * 60)
    print("بايثون: %s (%d بت)" % (platform.python_version(),
                                 64 if sys.maxsize > 2 ** 32 else 32))
    print("النظام: %s" % platform.platform())
    print("المفسّر: %s" % sys.executable)
    problems = []
    try:
        from PyQt5.QtCore import QT_VERSION_STR
        print("PyQt5: %s" % QT_VERSION_STR)
    except Exception as exc:
        problems.append("PyQt5 غير متاحة: %s" % exc)
    try:
        import miniaudio
        print("miniaudio: %s" % getattr(miniaudio, "__version__", "?"))
    except Exception as exc:
        problems.append("miniaudio غير متاحة: %s" % exc)
    if not pycaw_version():
        problems.append(
            "pycaw غير مثبتة، ومنزلق الصوت ومستوى الأجهزة لن يعملا. "
            "الحل: python -m pip install pycaw")
    try:
        import radio_engine
        engine = radio_engine.RadioEngine(
            log=lambda m: None, on_status=lambda t: None,
            on_now_playing=lambda t: None, on_stats=lambda k, b: None,
        )
        devices = engine.devices()
        print("أجهزة الإخراج (%d):" % len(devices))
        for name in devices:
            print("  - %s" % name)
        if not devices:
            problems.append("لم يُعثر على أي جهاز إخراج صوت")
    except Exception as exc:
        problems.append("تعذر قراءة أجهزة الصوت: %s" % exc)
    try:
        import radio_dragon
        countries = radio_dragon.fetch_countries()
        print("دليل المحطات: %d دولة" % len(countries))
        stations = radio_dragon.fetch_stations("MA")
        print("محطات المغرب المدعومة: %d" % len(stations))
        if stations:
            probe = radio_engine.IcyConnection(stations[0]["url_resolved"])
            probe.open()
            data = probe.read_audio(60000)
            print("اختبار بث فعلي: %s — %d بايت، ترميز %s، بيانات ICY: %s"
                  % (stations[0]["name"], len(data), probe.content_type or "?",
                     "نعم" if probe.metaint else "لا"))
            probe.close()
    except Exception as exc:
        problems.append("تعذر اختبار الشبكة أو دليل المحطات: %s" % exc)
    print("-" * 60)
    if problems:
        print("مشاكل:")
        for item in problems:
            print("  - %s" % item)
    else:
        print("كل شيء سليم. شغّل run.bat.")
    print("سجل البرنامج: %s" % os.path.join(
        os.environ.get("APPDATA") or os.path.expanduser("~"), "RadioDragon", "radio.log"))
    print("تشخيص الصوت: %s" % os.path.join(
        os.environ.get("APPDATA") or os.path.expanduser("~"), "RadioDragon", "volume-diag.txt"))
    return not problems


if __name__ == "__main__":
    if "--check" in sys.argv:
        check()
    else:
        install()
        check()
    try:
        input("\nاضغط Enter للإغلاق…")
    except EOFError:
        pass
