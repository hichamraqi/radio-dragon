# -*- coding: utf-8 -*-
"""تحديث الكود فقط.

المكتبات الثقيلة (PyQt5 وminiaudio وبايثون) تبقى في مكانها ولا تُنزَّل مرة أخرى.
التحديث ينزّل ملفاً صغيراً فيه ملفات الكود وحدها ويستبدلها في مجلد appcode،
ثم يعيد تشغيل البرنامج.
"""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

import appinfo

API_LATEST = "https://api.github.com/repos/%s/releases/latest" % appinfo.REPO
CODE_PREFIX = "RadioDragon-code-"
BASE_PREFIX = "RadioDragon-base-"


class UpdateError(Exception):
    pass


def _int_version(text):
    parts = []
    for piece in str(text).strip().lstrip("vV").split("."):
        digits = ""
        for ch in piece:
            if ch.isdigit():
                digits += ch
            else:
                break
        parts.append(int(digits or 0))
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:3])


def is_newer(candidate, current):
    return _int_version(candidate) > _int_version(current)


def exe_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def appcode_dir():
    """مجلد ملفات الكود التي يمكن استبدالها."""
    base = exe_dir()
    for cand in (
        os.path.join(base, "_internal", "appcode"),
        os.path.join(base, "appcode"),
        base,
    ):
        if os.path.isfile(os.path.join(cand, "appinfo.py")):
            return cand
    return base


def base_version():
    """إصدار المجلد الأساس (المكتبات) الذي بُني معه هذا الكود."""
    for path in (
        os.path.join(os.path.dirname(appcode_dir()), "base_version.txt"),
        os.path.join(exe_dir(), "base_version.txt"),
    ):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                text = fh.read().strip()
            if text:
                return text
        except Exception:
            continue
    return appinfo.MIN_BASE_VERSION


def _open(url, timeout):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": appinfo.USER_AGENT, "Accept": "application/vnd.github+json"},
    )
    return urllib.request.urlopen(req, timeout=timeout)


def latest_release(timeout=10):
    """يقرأ آخر إصدار على GitHub ويعيد معلومات التحديث."""
    with _open(API_LATEST, timeout) as resp:
        data = json.loads(resp.read().decode("utf-8", "replace"))
    assets = {}
    for item in data.get("assets") or []:
        name = item.get("name") or ""
        assets[name] = item
    code = None
    base = None
    for name, item in assets.items():
        if name.startswith(CODE_PREFIX) and name.endswith(".zip"):
            code = item
        elif name.startswith(BASE_PREFIX) and name.endswith(".zip"):
            base = item
    version = str(data.get("tag_name") or "").lstrip("vV")
    return {
        "version": version,
        "code": code,
        "base": base,
        "notes": data.get("body") or "",
    }


def download(url, timeout=120, chunk=65536):
    fd, path = tempfile.mkstemp(prefix="radiodragon-", suffix=".zip")
    os.close(fd)
    try:
        with _open(url, timeout) as resp, open(path, "wb") as out:
            while True:
                block = resp.read(chunk)
                if not block:
                    break
                out.write(block)
    except Exception:
        try:
            os.remove(path)
        except Exception:
            pass
        raise
    return path


def _safe_name(name):
    return bool(name) and name.endswith(".py") and "/" not in name and "\\" not in name


def apply_code_zip(zip_path):
    """يستبدل ملفات الكود من الحزمة بعد التحقق من بصمتها."""
    target = appcode_dir()
    with zipfile.ZipFile(zip_path) as bundle:
        try:
            manifest = json.loads(bundle.read("manifest.json").decode("utf-8"))
        except KeyError:
            raise UpdateError("الحزمة لا تحتوي ملف البيان manifest.json")
        version = str(manifest.get("version") or "")
        min_base = str(manifest.get("min_base") or "0")
        files = manifest.get("files") or {}
        if not files:
            raise UpdateError("الحزمة فارغة")
        if is_newer(min_base, base_version()):
            raise UpdateError(
                "هذا التحديث يحتاج نسخة كاملة أحدث من البرنامج (base %s)" % min_base
            )
        payload = {}
        for name, digest in files.items():
            if not _safe_name(name):
                raise UpdateError("اسم ملف غير مقبول في الحزمة: %s" % name)
            data = bundle.read(name)
            if hashlib.sha256(data).hexdigest() != digest:
                raise UpdateError("بصمة ملف لا تطابق البيان: %s" % name)
            payload[name] = data
    if not os.path.isdir(target):
        raise UpdateError("لم أجد مجلد الكود: %s" % target)
    staged = []
    try:
        for name, data in payload.items():
            tmp = os.path.join(target, name + ".new")
            with open(tmp, "wb") as fh:
                fh.write(data)
            staged.append((tmp, os.path.join(target, name)))
        for tmp, final in staged:
            os.replace(tmp, final)
    except OSError as exc:
        for tmp, _final in staged:
            try:
                os.remove(tmp)
            except Exception:
                pass
        raise UpdateError("تعذر الكتابة في مجلد البرنامج: %s" % exc)
    return version


def restart():
    """يعيد تشغيل البرنامج بعد التحديث."""
    if not getattr(sys, "frozen", False):
        return False
    try:
        subprocess.Popen([sys.executable] + sys.argv[1:], close_fds=True)
        return True
    except Exception:
        return False


def update_available(info=None):
    info = info or latest_release()
    return is_newer(info.get("version") or "", appinfo.APP_VERSION)
