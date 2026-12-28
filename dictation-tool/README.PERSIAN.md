# ابزار Typing Layer فارسی گفتار به متن (Persian Voice-to-Text)

این برنامه Global hotkey (Win+N) را برای استفاده از iotype.com به عنوان موتور تشخیص گفتگو (STT) برای typed متن فارسی استفاده می‌کند.

## ویژگی‌های اصلی

1. **Win+N**: کلید میان کلید جهانی برای روشن/خاموش کردن دیکتاتوری
2. **شناسایی فارسی لحظه‌به‌لحظه**: از طریق iotype.com به صورت لحظه‌به‌لحظه
3. ** inj متن**: متنrecognised دقیقاً در مکان نشانگر من curserTyped injected می‌شود
4. **آیکون سیستم‌بری**: وضعیت شنیدن را نشان می‌دهد و امکان خروج دارد
5. **مدیریت محدود کلمه**: FREE tier iotype (۲۰۰ کلمه هر ۱۵ دقیقه) - به میزان ۱۸۰ کلمه قبل از reset هشدار می‌دهد

## نصب و اجرا

```bash
# پوشه برنامه را باز کنید
cd dictation-tool

# وابستگی‌ها را نصب کنید
pip install -r requirements.txt

# playwright browsers را نصب کنید
python -m playwright install

# برنامه را اجرا کنید
python main.py
```

## ساخت فایل اجرایی .exe

```bash
pip install pyinstaller
pyinstaller --onefile --windowed --name "PersianDictation" --add-data "config.json;." main.py
```

فایل exehasil در پوشه `dist/` ایجاد می‌شود.

## مجوز microphone

اجرای برنامه اول، ویندوز popup "Allow ... to access your microphone?" نمایش می‌دهد. اجازه دهید "Enable" کنید.

## نحوه کار

1. برنامه را اجرا کنید - آیکون سیستم‌به (🎙️) در ناحیه Notification tray ظاهر می‌شود
2. روی آیکون کلیک کنید یا **Win+N** را بزنید تا دیکتاتوری شروع شود
3. یک جمله یا کلمه صحبت کنید - متن به صورتی لحظه‌به‑لحظه typed می‌شود
4. وقتی حدود ۱۸۰ کلمه شناسایی شود، موتور iotype reset می‌شود وSESSION جدید باز می‌شود
5. **Win+N** دوباره بزنید تا دیکتاتوری خاموش شود

## تنظیمات (config.json)

| کلید | Beschreibung | مقدار پیش‌فرض |
|------|-------------|--------------|
| `hotkey` | کلید میان کلید جهانی برای تعویض | `win+n` |
| `language` | زبان تشخیص گفتگو | `fa-IR` |
| `safety_margin_words` | تعداد کلمه قبل از هشدار_auto-reset | `180` |
| `max_words_per_session` | محدود رایگان iotype | `200` |
| `injection_method` | روش inj متن | `sendinput` یا `clipboard` |
| `browser_path` | مسیر исполняемого فایل Chrome | مسیر Chrome |
| `incognito_profile` | استفاده از پنجره incognito برای session‌های جدید | `true` |