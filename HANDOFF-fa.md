# بستهٔ تحویل جادوی اعداد

## محتویات
- `source/` نسخهٔ خوانا و قابل‌ویرایش سه فایل مرورگر است.
- فایل‌های ریشهٔ `index.html`، `admin.html` و `app-tracking.js` با `npm ci` و سپس `npm run build:release` به صورت مبهم‌شده ساخته می‌شوند؛ فایل تولیدشده را مستقیماً ویرایش نکنید.

## وضعیت و ادامهٔ کار
- فایل‌های اصلی بازی، داشبورد مدیر، رهگیری، SQL و Edge Function در بسته هستند.
- `supabase-config.js` عمداً مقادیر نمونه دارد؛ کلیدها را دستی در چت/GitHub نگذار.
- تابع `jad-api` و زیرساخت اولیه و ساختار ادغام روی Supabase نصب و سایت منتشر شده‌اند. ثبت رویداد در سایت عمومی و ادغام ساختگی در تراکنش بازگشتی بررسی شد؛ سپس direct insert بسته شد. هیچ ادغام واقعی انجام نشده است.
- کلید secretی که پیش‌تر در گفتگوی قبلی افشا شد باید در Supabase لغو و جایگزین شود. هیچ secretی در این ZIP وجود ندارد.
- تغییرات اصلی از شاخهٔ کاری GitHub منتشر شده‌اند؛ مخزن و پروژهٔ نامرتبط `exam` تغییر نکرده‌اند.
- قفل دامنه و مبهم‌سازی، محافظت مطلق نیستند؛ Edge Function/RLS مسئول امنیت نوشتن و خواندن داده‌اند.

## فایل‌های مهم
- `index.html`, `app-tracking.js`, `admin.html`
- `supabase/functions/jad-api/index.ts`, `supabase/config.toml`
- `supabase-schema.sql`, `supabase-secure-ingestion.sql`, `supabase-admin-delete-policy.sql`
