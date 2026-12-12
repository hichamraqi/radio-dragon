# -*- mode: python ; coding: utf-8 -*-
"""بناء راديو التنين: مجلد واحد (onedir) بدل ملف واحد.

السبب: مع onedir تبقى المكتبات الثقيلة في مكانها، فيصير إصلاح الكود
تنزيلاً صغيراً يستبدل ملفات مجلد appcode فقط.

يُبنى بـ: pyinstaller --noconfirm --clean RadioDragon.spec
"""

import os
import sys

from PyInstaller.utils.hooks import collect_all

HERE = os.path.abspath(os.path.dirname(SPEC))  # noqa: F821 (يوفّره PyInstaller)

datas = []
binaries = []
hiddenimports = []

# miniaudio: مكتبة الصوت الأصلية (DLL) تأتي مع الحزمة، فنأخذها كاملة.
for package in ("miniaudio",):
    pkg_datas, pkg_binaries, pkg_hidden = collect_all(package)
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden

# الواجهة تُستورد من داخل appcode وقت التشغيل، فلا يراها المحلّل؛ نصرّح بها.
hiddenimports += [
    "PyQt5.QtCore",
    "PyQt5.QtGui",
    "PyQt5.QtWidgets",
    # miniaudio يعتمد على cffi في وقت التشغيل فقط، والمحلّل لا يراه.
    "_cffi_backend",
    "cffi",
]

# كود التطبيق نفسه: يُنسخ كما هو ليصبح قابلاً للاستبدال بتحديث صغير.
_app_datas = []
for _root, _dirs, _files in os.walk(os.path.join(HERE, "app")):
    _dirs[:] = [d for d in _dirs if d != "__pycache__"]
    for _name in _files:
        if _name.endswith(".py"):
            _app_datas.append((os.path.join(_root, _name), "appcode"))
datas += _app_datas

# إصدار المجلد الأساس، ليقرأه المحدّث داخل البرنامج.
base_version_file = os.path.join(HERE, "base_version.txt")
if os.path.isfile(base_version_file):
    datas += [(base_version_file, ".")]

# مكتبة VC++: كثير من أجهزة ويندوز لا تحتويها، وهي سبب شائع لفشل
# تحميل Qt5Core.dll أو miniaudio. نأخذها من بيئة البناء إن وُجدت.
VC_RUNTIME = (
    "msvcp140.dll",
    "msvcp140_1.dll",
    "msvcp140_2.dll",
    "vcruntime140.dll",
    "vcruntime140_1.dll",
    "concrt140.dll",
)
_search_dirs = [
    os.path.dirname(sys.base_prefix),
    os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32"),
    os.path.dirname(sys.executable),
]
for dll in VC_RUNTIME:
    for folder in _search_dirs:
        candidate = os.path.join(folder, dll)
        if os.path.isfile(candidate):
            binaries.append((candidate, "."))
            break

block_cipher = None

a = Analysis(  # noqa: F821
    [os.path.join(HERE, "bootstrap.py")],
    pathex=[HERE],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "unittest", "pydoc_data", "test"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="RadioDragon",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
)

coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="RadioDragon",
)
