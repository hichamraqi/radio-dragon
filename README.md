# راديو التنين / Radio Dragon

مشغل إذاعات إنترنت صغير لـ Windows، مصمم لقارئ الشاشة NVDA.

## التشغيل

1. نزّل `RadioDragon-base-<الإصدار>.zip` من صفحة Releases.
2. فك ضغطه في مجلد ثابت (مثل `C:\Users\<اسمك>\RadioDragon`) — لا تشغّله من داخل ملف مضغوط.
3. شغّل `RadioDragon.exe` من داخل المجلد.

المجلد كامل لأن البرنامج يحتاج ملفاته بجانبه، لكن هذا ما يجعل التحديث صغيراً:
إصلاح الكود ينزّل عشرات الكيلوبايتات فقط بدل عشرات الميغابايت.

الأسهم تختار المحطة، Enter تشغّل، S توقف، R تسجّل، Alt+A إعلان اسم الأغنية،
Ctrl+H سجل الأغاني، Ctrl+D الدولة، Ctrl+O جهاز الإخراج، Ctrl+T المخزن،
Ctrl+N الآن يعمل، Ctrl+I معلومات المحطة، Ctrl+U تحديث البرنامج.
وكل الأوامر على Menu أو Shift+F10.

## التحديث

- **Ctrl+U داخل البرنامج**: ينزّل حزمة الكود وحدها (نحو 25 كيلوبايت)،
  يستبدل ملفات `_internal\appcode`، ثم يعيد تشغيل نفسه. هذا هو الطريق العادي.
- **نسخة كاملة**: فقط إذا تغيّرت مكتبة (PyQt5 أو miniaudio). البرنامج يقول ذلك
  برسالة واضحة، وحينها نزّل `RadioDragon-base-*.zip` من جديد.

## إذا لم يفتح البرنامج

البرنامج يكتب أي عطل في ملفين:

- `RadioDragon-crash.log` بجانب `RadioDragon.exe`
- `%APPDATA%\RadioDragon\crash.log`

ويعرض رسالة فيها آخر سطور العطل يمكن نسخها وإرسالها. سجل التشغيل العادي في
`%APPDATA%\RadioDragon\radio.log` ويُفتح من داخل البرنامج بـ Ctrl+L.

## البناء

البناء يجري على GitHub Actions (windows-latest):

```powershell
python -m pip install -r requirements.txt pyinstaller
pyinstaller --noconfirm --clean RadioDragon.spec
python tools/make_artifacts.py dist\RadioDragon dist
```

سير العمل في `.github/workflows/build-exe.yml`: يبني، يشغّل البرنامج فعلياً
ويتأكد أنه وصل إلى شاشته الأولى، يجهّز الحزمتين، ثم يجرّب استبدال الكود بحزمة
التحديث ويعيد التشغيل مرة ثانية قبل النشر.

## الملفات

- `bootstrap.py` — نقطة التشغيل: يسجّل الأعطال أولاً ثم يحمّل الكود من `appcode`.
- `app/radio_dragon.py` — الواجهة والنوافذ.
- `app/radio_engine.py` — محرك البث والتسجيل (اتصال واحد فقط، إعادة وصل في مكانها).
- `app/countries_ar.py` — أسماء الدول بالعربية.
- `app/appinfo.py` — الإصدار واسم المستودع.
- `app/crashlog.py` — كتابة الأعطال وإظهارها.
- `app/updater.py` — تحديث الكود وحده.
- `tools/make_artifacts.py` — تجهيز حزمتي base وcode.
- `tools/smoke_test.ps1` — اختبار التشغيل.
- `README-ar.md` — دليل المستخدم بالعربية الفصحى.
- `freeaudio-diagnosis-ar.md` — تشخيص مشاكل الصوت.
