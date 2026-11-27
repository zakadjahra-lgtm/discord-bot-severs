# FalixNodes Discord Bot

بوت ديسكورد للتحكم بسيرفراتك في [FalixNodes](https://client.falixnodes.net/) (تشغيل / إيقاف / إعادة تشغيل / إجبار الإغلاق / الحالة) عبر أوامر Slash، باستخدام Falix Public API v2.

## الأوامر

| الأمر | الوظيفة |
| --- | --- |
| `/servers` | عرض سيرفراتك ومعرّفاتها |
| `/start server:<اسم>` | تشغيل سيرفر |
| `/stop server:<اسم>` | إيقاف سيرفر |
| `/restart server:<اسم>` | إعادة تشغيل |
| `/kill server:<اسم>` | إجبار السيرفر على الإغلاق |
| `/status server:<اسم>` | عرض حالة السيرفر |
| `/ask prompt:<سؤال>` | اسأل ChatGPT (يتذكر آخر المحادثة) |
| `/clear` | مسح ذاكرة المحادثة |

اسم السيرفر يظهر بالإكمال التلقائي أثناء الكتابة. كل الردود تظهر لك أنت فقط (ephemeral).

## ما الذي تم عمله

- بوت مكتوب بـ Python (`discord.py`) في ملف `bot.py`، يتصل بـ `https://client.falixnodes.net/api/v2` ويرسل الإشارات إلى `POST /servers/{id}/power`.
- **الأسرار لا توجد داخل الكود ولا داخل الـ exe.** التوكن ومفتاح الـ API يُقرآن من ملف `.env` بجانب البرنامج (أو من متغيرات البيئة).
- قفل أمان: البوت يرفض أي مستخدم ليس في `ALLOWED_USER_IDS`، لأنه يتحكم بسيرفراتك الحقيقية.
- ملف `.github/workflows/build.yml` يبني `FalixBot.exe` تلقائياً على GitHub Actions (Windows + PyInstaller) وينشره في صفحة Releases عند إنشاء وسم `v*`.
- `.gitignore` يمنع رفع ملف `.env` بالخطأ.

## التشغيل (الطريقة الأسهل: ملف exe)

1. من صفحة **Releases** حمّل `FalixBot.exe`.
2. ضعه في مجلد، وأنشئ بجانبه ملفاً باسم `.env` بهذا المحتوى (انظر `.env.example`):
   ```
   DISCORD_TOKEN=توكن_البوت
   FALIX_API_KEY=flx_live_مفتاحك
   ALLOWED_USER_IDS=معرف_حسابك_في_ديسكورد
   ```
3. شغّل `FalixBot.exe`.

## التشغيل من الكود

```bash
pip install -r requirements.txt
cp .env.example .env   # عدّله بقيمك
python bot.py
```

## نشر نسخة exe جديدة

```bash
git tag v1.0.0
git push origin v1.0.0
```

بعد دقائق يظهر `FalixBot.exe` في Releases. يمكنك أيضاً تشغيل الـ workflow يدوياً من تبويب Actions.

## إعداد المفاتيح

- **توكن البوت:** [Discord Developer Portal](https://discord.com/developers/applications) ← Bot ← Reset Token. ادعُ البوت بصلاحية `applications.commands`.
- **مفتاح Falix:** لوحة Falix ← Tools ← API keys. أعطه صلاحيات `servers:read` و `servers:power` فقط، فهذا كافٍ.
- **معرّف حسابك:** في ديسكورد فعّل Developer Mode ثم انقر بيمين على اسمك ← Copy User ID.

## ملاحظات

- في الخطة المجانية قد يطلب Falix تحققاً قبل التشغيل، وعندها يعرض البوت رابط التحقق، افتحه ثم أعد المحاولة خلال 5 دقائق.
- الحد الافتراضي للطلبات 60 في الدقيقة لكل مفتاح.
- لا تشارك `.env` أو تضع مفاتيحك في مستودع عام.

## الإصدار 1.1

- **ذكاء اصطناعي:** أمر `/ask` يتصل بـ OpenAI (ChatGPT). ضع `OPENAI_API_KEY` في `.env` (والنموذج الافتراضي `gpt-4o-mini`، غيّره بـ `OPENAI_MODEL`). كل استخدام يُحسب على مفتاحك، لذلك الأمر مقصور على `ALLOWED_USER_IDS`.
- **تشغيل تلقائي:** عند أول تشغيل لملف exe على ويندوز، يسجّل نفسه ليشتغل عند تشغيل الجهاز. لإيقاف ذلك ضع `AUTOSTART=0` في `.env`.
- **البوت يعمل ما دام جهازك شغالاً.** لتشغيل 24 ساعة يلزم جهاز أو استضافة تعمل دائماً.
- **مفتاح OpenAI يبقى في `.env` فقط**، ولا يوضع في الكود ولا في الـ exe.
