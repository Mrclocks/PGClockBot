---
id: deploy-docs
---

## قدم‌ها
1. همهٔ فایل‌های پوشهٔ `app/web/static/guide/` را روی هاست یا سرور دامنه‌تان بریزید.
2. در فایل `.env` پنل این خط را بنویسید:

```env
DOCS_BASE_URL="https://docs.example.com"
```

3. پنل را دوباره راه‌اندازی کنید. از این به بعد همهٔ «؟»ها به دامنهٔ شما می‌روند.

## مثال
فایل‌ها روی `docs.example.com` است. در پنل «؟» کنار «پلن‌ها» را بزنید؛ `docs.example.com/plans/` باز می‌شود.

## نمونهٔ Nginx
```nginx
server {
  listen 80;
  server_name docs.example.com;
  root /var/www/pgclock-docs;
  index index.html;
  location / {
    try_files $uri $uri/ $uri/index.html =404;
  }
}
```

## نکته‌ها
- اگر این کار را نکنید، راهنما روی خود پنل در `/help/` باز است و کم و کسری ندارد.
- بعد از هر آپدیت پنل، فایل‌ها را دوباره کپی کنید.

## خطاهای رایج
### «؟» هنوز راهنمای خود پنل را باز می‌کند
بعد از نوشتن `DOCS_BASE_URL` پنل را دوباره راه‌اندازی نکرده‌اید.
