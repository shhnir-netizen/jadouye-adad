# بستهٔ تحویل جادوی اعداد

## محتویات
- `source/` نسخهٔ خوانا و قابل‌ویرایش پروژه است.
- `obfuscated-release/` نسخهٔ مبهم‌شدهٔ سمت مرورگر برای انتشار است. کد اصلی خوانا را با این نسخه جایگزین نکن؛ تغییرات را در `source/` انجام بده و بعد خروجی انتشار را دوباره بساز.

## وضعیت و ادامهٔ کار
- فایل‌های اصلی بازی، داشبورد مدیر، رهگیری، SQL و Edge Function در بسته هستند.
- `supabase-config.js` عمداً مقادیر نمونه دارد؛ کلیدها را دستی در چت/GitHub نگذار.
- Edge Function و migrationهای ingestion امن و حذف مدیر هنوز روی Supabase منتشر/اجرا نشده‌اند. پیش از قطع direct insert، ابتدا تابع را deploy و تست کن؛ سپس migration و `app-tracking.js` تازه را منتشر کن.
- کلید secretی که پیش‌تر در گفتگوی قبلی افشا شد باید در Supabase لغو و جایگزین شود. هیچ secretی در این ZIP وجود ندارد.
- به‌روزرسانی GitHub از این گفتگوی Agent انجام نشده است. در Coding chat ابتدا مخزن دقیق بازی را انتخاب کن؛ مخزن آزمون `exam` را تغییر نده.
- قفل دامنه و مبهم‌سازی، محافظت مطلق نیستند؛ Edge Function/RLS مسئول امنیت نوشتن و خواندن داده‌اند.

## فایل‌های مهم
- `index.html`, `app-tracking.js`, `admin.html`
- `supabase/functions/jad-api/index.ts`, `supabase/config.toml`
- `supabase-schema.sql`, `supabase-secure-ingestion.sql`, `supabase-admin-delete-policy.sql`
