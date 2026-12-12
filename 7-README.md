# راديو التنين / Radio Dragon

مشغل إذاعات إنترنت صغير لـ Windows، مصمم لقارئ الشاشة NVDA.

النسخة الجاهزة: ملف `RadioDragon.exe` واحد يحتوي كل شيء (PyQt5 + miniaudio + بايثون).
لا يحتاج تثبيت بايثون ولا تشغيل أي `.bat`.

## التشغيل

1. نزّل `RadioDragon.exe` من صفحة Releases.
2. شغّله بالنقر المزدوج. أول تشغيل يستغرق ثوانٍ لأنه يفك ضغط الملفات المؤقتة.

الأسهم تختار المحطة، Enter تشغّل، S توقف، R تسجّل، Alt+A إعلان اسم الأغنية،
Ctrl+H سجل الأغاني، Ctrl+D الدولة، Ctrl+O جهاز الإخراج، Ctrl+T المخزن،
Ctrl+N الآن يعمل، Ctrl+I معلومات المحطة. وكل الأوامر على Menu أو Shift+F10.

## البناء

البناء يجري على GitHub Actions (windows-latest) بـ PyInstaller:

```powershell
python -m pip install -r requirements.txt pyinstaller
pyinstaller --noconfirm --clean --onefile --windowed --name RadioDragon `
  --collect-all miniaudio --hidden-import countries_ar --hidden-import radio_engine radio_dragon.py
```

سير العمل في `.github/workflows/build-exe.yml`، ويُرفع الناتج إلى Releases.

## الملفات

- `radio_dragon.py` — الواجهة والنوافذ.
- `radio_engine.py` — محرك البث والتسجيل (اتصال واحد فقط، إعادة وصل في مكانها).
- `countries_ar.py` — أسماء الدول بالعربية.
- `README-ar.md` — دليل المستخدم بالعربية الفصحى.
- `freeaudio-diagnosis-ar.md` — تشخيص مشاكل الصوت.
