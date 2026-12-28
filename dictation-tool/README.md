# Persian Voice-to-Text Typing Layer

## ابزار Dialect (Persian Dictation Tool)

این ابزار Global hotkey (Win+N) استفاده از تشخیص گفتگو iotype.com برای typed متن فارسی به کجای focused window inj می‌کند.

## ویژگی‌ها

- **Win+N**: روشن/ خاموش بودن دیکتاتوری سیستم‌وار
- **شناسایی فارسی (Farsi)**: از طریق iotype.com (محرک رایگان ۲۰۰ کلمه)
- **پیوب پرداخت**: در هر برنامه focussed window whereever
- **آیکون سیستم‌بری**: status indication + Exit
- **محافظة کلمه**: بهazard ۱۸۰ کلمه قبل از reset ۲۰۰ کلمه تفریحی

## نصب

```bash
# کلون یا کپی پوشه
cd dictation-tool

# وابستگی‌ها را نصب کنید
pip install -r requirements.txt

# playwright browsers را نصب کنید
python -m playwright install

# اجرا
python main.py
```

## نحوه کار

1. برنامه را اجرا کنید - آیکون سیستم‌بيه (🎙️) درNotifications tray ظاهر می‌شود
2. روی آیکون کلیک کنید یا **Win+N** را بزنید تا دیکتاتوری شروع شود
3. پایانواژه را صحبت کنید - متن به صورتی لحظه‌به‌ لحظه typed می‌شود
4. وقتی حدود ۱۸۰ کلمه شناسایی شود، موتور iotype reset می‌شود و جلسه جدید می-opens
5. **Win+N** دوباره بزنید تا دیکتاتوری خاموش شود

## تنظیمات (config.json)

| کلید | Beschreibung | مقدار پیش‌فرض |
|------|-------------|--------------|
| `hotkey` | Global hotkey for toggle | `win+n` |
| `language` | Speech recognition language | `fa-IR` |
| `safety_margin_words` | Words before auto-reset | `180` |
| `max_words_per_session` | Free tier limit | `200` |
| `injection_method` | How text is injected | `sendinput` or `clipboard` |
| `browser_path` | Chrome path for fallback | Chrome executable path |
| `incognito_profile` | Use incognito for fresh sessions | `true` |

## ساخت فایل اجرایی .exe (PyInstaller)

```bash
pip install pyinstaller
pyinstaller --onefile --windowed --name "PersianDictation" --add-data "config.json;." main.py
```

فایل exehasil در پوشه `dist/` ایجاد می‌شود.

## مجوز microphone

اولین ejecut runs، Windows popup permission microphone می‌دهد. اجازه دهید "Enable" کنید.

## تغییرات و نسخه‌ها

- v1.0.0: نسخه اولیه با پشتیبانی از iotype.com STT
- Supports free tier: 200 words per 15-minute session
- Auto-reset at safety margin (180 words)
- Windows 11 compatible, no admin rights required