#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""يبني حزمة مسطّحة من المجلد الذي يعمل فعلاً، ويفشل إن نقص أي موديول محلي.

العطل الذي أوجب هذا الملف: بُنيت حزمة من قائمة ملفات مختارة يدوياً، فسقط
countries_ar.py، وتوقّف البرنامج عند الاستيراد قبل أن يوجد أي سجل. القاعدة الآن:
ما يستورده البرنامج يُشحن، وإلا فشل البناء.

الاستخدام:
    python tools/pack_flat.py <مجلد المصدر> <ملف.zip> [--entry radio_dragon.py]

يفحص بعد البناء:
  1. أن كل استيراد محلي موجود داخل الحزمة.
  2. أن الحزمة تعمل: تُفكّ في مجلد فارغ ويُشغَّل مدخلها هناك، ويجب أن يظهر
     سطر «النافذة ظاهرة» في app.log.
"""

import ast
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile

ENTRY = "radio_dragon.py"
SMOKE_SECONDS = 8

# مكتبات خارجية معروفة. أي استيراد آخر لا يوجد محلياً ولا في هذه القائمة
# يُعدّ موديولاً محلياً سقط من الحزمة، وهذا بالضبط ما فاتنا مرة.
THIRD_PARTY = {
    "PyQt5", "miniaudio", "pycaw", "comtypes", "psutil", "cffi",
    "pkg_resources", "setuptools", "win32api", "win32con",
}


def local_imports(path, source_dir):
    """أسماء الموديولات المحلية التي يستوردها ملف (استيراداً مباشراً)."""
    try:
        tree = ast.parse(open(path, encoding="utf-8").read())
    except Exception as exc:
        raise SystemExit("تعذر تحليل %s: %s" % (path, exc))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                continue
            if node.module:
                names.add(node.module.split(".")[0])
    found = set()
    missing = []
    for name in sorted(names):
        candidate = os.path.join(source_dir, name + ".py")
        if os.path.isfile(candidate):
            found.add(name + ".py")
            continue
        if os.path.isdir(os.path.join(source_dir, name)):
            found.add(name)
            continue
        if name in THIRD_PARTY or name in sys.builtin_module_names:
            continue
        try:
            import importlib.util

            if importlib.util.find_spec(name) is not None:
                continue
        except Exception:
            pass
        missing.append(name)
    if missing:
        raise SystemExit(
            "استيراد بلا ملف: %s — %s يستوردها ولا توجد في %s وليست مكتبة خارجية معروفة."
            % (", ".join(missing), os.path.basename(path), source_dir))
    return found


def collect(source_dir, entry=ENTRY):
    """كل الملفات التي يحتاجها البرنامج فعلاً، بدءاً من المدخل."""
    needed = set()
    queue = [entry]
    while queue:
        name = queue.pop()
        path = os.path.join(source_dir, name)
        if not os.path.isfile(path):
            raise SystemExit("المدخل أو الموديول غير موجود: %s" % name)
        if name in needed:
            continue
        needed.add(name)
        for dependency in local_imports(path, source_dir):
            if dependency not in needed:
                queue.append(dependency)
    return sorted(needed)


def build(source_dir, out_zip, files):
    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in files:
            archive.write(os.path.join(source_dir, name), name)


def check_archive(out_zip, files, entry=ENTRY):
    with zipfile.ZipFile(out_zip) as archive:
        names = set(archive.namelist())
    missing = [name for name in files if name not in names]
    if missing:
        raise SystemExit("الحزمة ناقصة: %s" % ", ".join(missing))
    with tempfile.TemporaryDirectory() as folder:
        with zipfile.ZipFile(out_zip) as archive:
            archive.extractall(folder)
        for name in files:
            if not os.path.isfile(os.path.join(folder, name)):
                raise SystemExit("لم يُفكّ %s" % name)
        env = dict(os.environ)
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["PYTHONIOENCODING"] = "utf-8"
        env["APPDATA"] = os.path.join(folder, "_appdata")
        process = subprocess.Popen(
            [sys.executable, os.path.join(folder, entry)],
            cwd=folder, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        try:
            out, err = process.communicate(timeout=SMOKE_SECONDS)
            exited = True
        except subprocess.TimeoutExpired:
            process.kill()
            out, err = process.communicate()
            exited = False
        log_path = os.path.join(folder, "_appdata", "RadioDragon", "app.log")
        log_text = ""
        if os.path.isfile(log_path):
            log_text = open(log_path, encoding="utf-8").read()
        if exited:
            raise SystemExit(
                "الحزمة لا تبقى حيّة: خرجت قبل %d ثانية.\nstdout: %s\nstderr: %s\nlog: %s"
                % (SMOKE_SECONDS, out.decode("utf-8", "replace")[-800:],
                   err.decode("utf-8", "replace")[-800:], log_text[-800:]))
        if "النافذة ظاهرة" not in log_text:
            raise SystemExit(
                "الحزمة عملت لكن لا أثر للنافذة في السجل:\n%s" % log_text[-800:])
        return log_text


def main(argv):
    if len(argv) < 3:
        raise SystemExit(__doc__)
    source_dir = os.path.abspath(argv[1])
    out_zip = os.path.abspath(argv[2])
    entry = ENTRY
    if "--entry" in argv:
        entry = argv[argv.index("--entry") + 1]
    files = collect(source_dir, entry)
    if "--extra" in argv:
        for name in argv[argv.index("--extra") + 1].split(","):
            name = name.strip()
            if not name:
                continue
            if not os.path.isfile(os.path.join(source_dir, name)):
                raise SystemExit("ملف إضافي غير موجود: %s" % name)
            if name not in files:
                files.append(name)
        files.sort()
    build(source_dir, out_zip, files)
    print("الحزمة: %s" % out_zip)
    print("الملفات (%d): %s" % (len(files), ", ".join(files)))
    log_text = check_archive(out_zip, files, entry)
    print("فحص التشغيل من الحزمة: نجح")
    for line in log_text.strip().splitlines()[-4:]:
        print("  " + line)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
