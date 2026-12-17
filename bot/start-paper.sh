#!/usr/bin/env bash
# ربات فرمول برد ۷۰٪ — حالت کاغذی (رایگان، بدون کلید API)
set -e
cd "$(dirname "$0")"

if ! command -v python3 >/dev/null 2>&1; then
    echo "پایتون نصب نیست. ابتدا Python 3.10+ نصب کنید."
    exit 1
fi

[ -f config.json ] || cp config.example.json config.json
echo "در حال نصب کتابخانه‌ها..."
python3 -m pip install -r requirements.txt -q

echo "شروع معامله‌ی کاغذی... (توقف: Ctrl+C)"
python3 trading_bot.py --mode paper --config config.json
