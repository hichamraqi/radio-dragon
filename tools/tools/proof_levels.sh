#!/bin/sh
# إثبات إعادة التشغيل بعمليتين منفصلتين: يضبط في الأولى، ويقرأ من ويندوز في الثانية.
set -e
ROOT="$1"
PROOF=$(mktemp -d)
export PROOF_WINDOWS_STATE="$PROOF/windows.json"
export APPDATA="$PROOF/appdata"
export PYTHONPATH="$ROOT/tools/fakewin:$ROOT"
export PYTHONIOENCODING=utf-8
mkdir -p "$APPDATA"
printf '{"dev-vm": 1.0, "dev-spk": 0.9}' > "$PROOF_WINDOWS_STATE"
echo "--- العملية الأولى: ضبط 37% في نافذة الأجهزة"
python3 "$ROOT/tools/proof_levels_run.py" 1 2>&1 | grep -E '^(SET|حفظ مستوى)'
echo "--- ويندوز نسي المستوى: أُعيد إلى 100%"
printf '{"dev-vm": 1.0, "dev-spk": 0.9}' > "$PROOF_WINDOWS_STATE"
echo "--- العملية الثانية: تشغيل جديد"
python3 "$ROOT/tools/proof_levels_run.py" 2 2>&1 | grep -E '^(START|READBACK|RESULT|أُعيد المستوى|مستويات الأجهزة)'
echo "--- ملف ويندوز المزيّف بعد كل شيء:"
cat "$PROOF_WINDOWS_STATE"; echo
rm -rf "$PROOF"
