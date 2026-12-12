#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""يجهّز ملفَي النشر: الحزمة الكاملة (base) وحزمة الكود الصغيرة (code).

يُشغَّل بعد البناء:
    python tools/make_artifacts.py dist/RadioDragon dist
"""

import hashlib
import json
import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.abspath(os.path.dirname(__file__)))
APP_DIR = os.path.join(ROOT, "app")


def app_version():
    namespace = {}
    with open(os.path.join(APP_DIR, "appinfo.py"), "r", encoding="utf-8") as fh:
        exec(compile(fh.read(), "appinfo.py", "exec"), namespace)
    return namespace["APP_VERSION"], namespace["MIN_BASE_VERSION"]


def write_code_zip(out_dir, version, min_base):
    names = sorted(n for n in os.listdir(APP_DIR) if n.endswith(".py"))
    files = {}
    path = os.path.join(out_dir, "RadioDragon-code-%s.zip" % version)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as bundle:
        for name in names:
            with open(os.path.join(APP_DIR, name), "rb") as fh:
                data = fh.read()
            files[name] = hashlib.sha256(data).hexdigest()
            bundle.writestr(name, data)
        manifest = {"version": version, "min_base": min_base, "files": files}
        bundle.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    return path


def write_base_zip(bundle_dir, out_dir, version):
    internal = os.path.join(bundle_dir, "_internal")
    if os.path.isdir(internal):
        with open(os.path.join(internal, "base_version.txt"), "w", encoding="utf-8") as fh:
            fh.write(version + "\n")
    path = os.path.join(out_dir, "RadioDragon-base-%s.zip" % version)
    count = 0
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as bundle:
        for folder, _dirs, files in os.walk(bundle_dir):
            for name in files:
                full = os.path.join(folder, name)
                rel = os.path.relpath(full, bundle_dir)
                bundle.write(full, rel)
                count += 1
    return path, count


def main():
    if len(sys.argv) < 3:
        print("usage: make_artifacts.py <bundle_dir> <out_dir>")
        return 2
    bundle_dir = sys.argv[1]
    out_dir = sys.argv[2]
    os.makedirs(out_dir, exist_ok=True)
    version, min_base = app_version()
    base_path, count = write_base_zip(bundle_dir, out_dir, version)
    code_path = write_code_zip(out_dir, version, min_base)
    for path in (base_path, code_path):
        print("%s %d %s" % (os.path.basename(path), os.path.getsize(path), hashlib.sha256(open(path, "rb").read()).hexdigest()))
    print("base_files=%d version=%s" % (count, version))
    return 0


if __name__ == "__main__":
    sys.exit(main())
