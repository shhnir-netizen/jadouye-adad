# -*- coding: utf-8 -*-
"""
بک‌تست ۴ استراتژی مبتنی بر ایچیموکو از دوره آموزشی (جلسات ۱۱ تا ۱۴)
روی دیتای ۱ دقیقه‌ای بیت‌کوین (BTCUSDT - بایننس)

منبع دیتا: https://github.com/bluckyprime/btc-market-dashboard
فایل: BTC_1m_2025_to_8.9.26.csv  (از 2025-01-01 تا 2026-12-15)

قوانین استراتژی‌ها (فرموله‌سازی از روی حاشیه‌نویسی‌های ویدیو):
  S1 (جلسه ۱۱): کراس تنکان/کیجون + کف دوتایی (دره‌های مشابه) در حمایت، حد سود ۲R
  S2 (جلسه ۱۲): ایچیموکوی کامل + فیلتر ابر کومو، حد سود ۲R
  S3 (جلسه ۱۳): شکست مقاومت/حمایت افقی + حرکت اندازه‌گیری‌شده
  S4 (جلسه ۱۴): ساختار روزانه (روند) + شکست سقف/کف سوینگ، حد سود ۲R

اجرا:  /tmp/venv/bin/python backtest/ichimoku_backtest.py
"""
import numpy as np
import pandas as pd

DATA = "/tmp/btcdata/btc-market-dashboard-main/BTC_1m_2025_to_8.9.26.csv"

# ---------------------------------------------------------------- دیتا
df = pd.read_csv(DATA, parse_dates=["timestamp"])
df = df.sort_values("timestamp").drop_duplicates("timestamp").reset_index(drop=True)
print(f"دیتا: {len(df):,} کندل ۱ دقیقه‌ای | از {df.timestamp.iloc[0]} تا {df.timestamp.iloc[-1]}")

H = df["high"].to_numpy()
L = df["low"].to_numpy()
C = df["close"].to_numpy()
TS = df["timestamp"]

# ---------------------------------------------------------------- ایچیموکو (9,26,52)
tenkan = (df["high"].rolling(9).max() + df["low"].rolling(9).min()) / 2
kijun = (df["high"].rolling(26).max() + df["low"].rolling(26).min()) / 2
span_a = ((tenkan + kijun) / 2).shift(26)
span_b = ((df["high"].rolling(52).max() + df["low"].rolling(52).min()) / 2).shift(26)
cloud_top = pd.concat([span_a, span_b], axis=1).max(axis=1)
cloud_bot = pd.concat([span_a, span_b], axis=1).min(axis=1)
df["tenkan"], df["kijun"] = tenkan, kijun
df["cloud_top"], df["cloud_bot"] = cloud_top, cloud_bot

T = tenkan.to_numpy()
K = kijun.to_numpy()
CT = cloud_top.to_numpy()
CB = cloud_bot.to_numpy()

# کراس‌ها
cross_up = np.zeros(len(df), bool)    # تنکان از پایین کیجون رو قطع می‌کنه
cross_dn = np.zeros(len(df), bool)
cross_up[1:] = (T[:-1] <= K[:-1]) & (T[1:] > K[1:])
cross_dn[1:] = (T[:-1] >= K[:-1]) & (T[1:] < K[1:])


def outcome(entry, stop, target, direction, start, max_bars):
    """بررسی نتیجه معامله: رسیدن به تارگت قبل از استاپ؟ (محافظه‌کارانه: اگر در یک کندل هر دو خورد، استاپ حساب می‌شود)"""
    end = min(start + max_bars, len(df) - 1)
    if direction == "long":
        for i in range(start, end + 1):
            if L[i] <= stop:
                return "loss", i
            if H[i] >= target:
                return "win", i
    else:
        for i in range(start, end + 1):
            if H[i] >= stop:
                return "loss", i
            if L[i] <= target:
                return "win", i
    # تایم‌اوت: خروج در قیمت پایانی
    exit_px = C[end]
    r = (exit_px - entry) / (entry - stop) if direction == "long" else (entry - exit_px) / (stop - entry)
    return "timeout", r


def run_trades(signals, max_bars, label):
    """signals: لیست (index, entry, stop, target, direction)"""
    wins = losses = timeouts = 0
    r_sum = 0.0
    for idx, entry, stop, target, direction in signals:
        res, info = outcome(entry, stop, target, direction, idx + 1, max_bars)
        if res == "win":
            wins += 1
            r_sum += 2.0
        elif res == "loss":
            losses += 1
            r_sum += -1.0
        else:
            timeouts += 1
            r_sum += info
    n = wins + losses + timeouts
    resolved = wins + losses
    wr = wins / resolved * 100 if resolved else 0
    exp = r_sum / n if n else 0
    print(f"{label}: معاملات={n} | برد={wins} باخت={losses} تایم‌اوت={timeouts} | "
          f"درصد موفقیت={wr:.1f}% | میانگین R={exp:+.3f}")
    return dict(n=n, wins=wins, losses=losses, timeouts=timeouts, wr=wr, exp=exp)


# ---------------------------------------------------------------- سوینگ‌ها (فرکتال n=5)
N = 5
roll_min = df["low"].rolling(2 * N + 1, center=True).min().to_numpy()
roll_max = df["high"].rolling(2 * N + 1, center=True).max().to_numpy()
swing_low_idx = np.where(L == roll_min)[0]
swing_high_idx = np.where(H == roll_max)[0]
# سوینگ در کندل i فقط در کندل i+N قطعی می‌شود (بدون lookahead)
swing_low_known = {i + N: L[i] for i in swing_low_idx if i + N < len(df)}
swing_high_known = {i + N: H[i] for i in swing_high_idx if i + N < len(df)}

# ================================================================ استراتژی ۱
# کف دوتایی: دو سوینگ‌لو متوالی با اختلاف ≤ ۰٫۱۵٪ و فاصله ۱۰ تا ۲۰۰ کندل،
# با یک سقف میانی حداقل ۰٫۱۵٪ بالاتر. ورود: اولین کراس صعودی تنکان/کیجون بعد از کف دوم.
print("\n--- استراتژی ۱ (جلسه ۱۱): کف دوتایی + کراس تنکان/کیجون، حد سود ۲R ---")
known_lows = sorted(swing_low_known.items())  # (idx_known, price)
sig1_long, sig1_short = [], []
used = set()
for j in range(len(known_lows) - 1):
    (a, p1), (b, p2) = known_lows[j], known_lows[j + 1]
    if not (10 <= b - a <= 200):
        continue
    if abs(p2 - p1) / p1 > 0.0015:
        continue
    mid_peak = H[a:b + 1].max() if b > a else 0
    if mid_peak < max(p1, p2) * 1.0015:
        continue
    # اولین کراس صعودی بعد از b (حداکثر ۱۰۰ کندل بعد)
    for i in range(b + 1, min(b + 101, len(df))):
        if cross_up[i] and C[i] > p2:
            entry = C[i]
            stop = p2 * 0.9995
            if entry > stop:
                sig1_long.append((i, entry, stop, entry + 2 * (entry - stop), "long"))
            break
# سقف دوتایی (قرینه برای شورت)
known_highs = sorted(swing_high_known.items())
for j in range(len(known_highs) - 1):
    (a, p1), (b, p2) = known_highs[j], known_highs[j + 1]
    if not (10 <= b - a <= 200):
        continue
    if abs(p2 - p1) / p1 > 0.0015:
        continue
    mid_valley = L[a:b + 1].min() if b > a else 1e18
    if mid_valley > min(p1, p2) * 0.9985:
        continue
    for i in range(b + 1, min(b + 101, len(df))):
        if cross_dn[i] and C[i] < p2:
            entry = C[i]
            stop = p2 * 1.0005
            if stop > entry:
                sig1_short.append((i, entry, stop, entry - 2 * (stop - entry), "short"))
            break
r1l = run_trades(sig1_long, 1440, "S1 لانگ")
r1s = run_trades(sig1_short, 1440, "S1 شورت")

# مبنا: فقط کراس تنکان/کیجون بدون فیلتر کف دوتایی (برای سنجش ارزش فیلتر)
base_long = [(i, C[i], C[i] * 0.999, C[i] + 2 * (C[i] * 0.001), "long")
             for i in np.where(cross_up)[0] if not np.isnan(T[i])]
run_trades(base_long, 1440, "مبنا (فقط کراس، بدون فیلتر)")

# ================================================================ استراتژی ۲
# ایچیموکوی کامل + ابر: لانگ وقتی قیمت بالای ابر و تنکان بالای کیجون (کراس صعودی)
print("\n--- استراتژی ۲ (جلسه ۱۲): کراس + فیلتر ابر کومو، حد سود ۲R ---")
sig2_long, sig2_short = [], []
for i in np.where(cross_up)[0]:
    if np.isnan(CT[i]) or np.isnan(CB[i]):
        continue
    if C[i] > CT[i] and CB[i] < C[i] * 0.999:
        entry, stop = C[i], CB[i]
        sig2_long.append((i, entry, stop, entry + 2 * (entry - stop), "long"))
for i in np.where(cross_dn)[0]:
    if np.isnan(CT[i]) or np.isnan(CB[i]):
        continue
    if C[i] < CB[i] and CT[i] > C[i] * 1.001:
        entry, stop = C[i], CT[i]
        sig2_short.append((i, entry, stop, entry - 2 * (stop - entry), "short"))
r2l = run_trades(sig2_long, 1440, "S2 لانگ")
r2s = run_trades(sig2_short, 1440, "S2 شورت")

# ================================================================ استراتژی ۳
# شکست مقاومت/حمایت افقی (سقف/کف ۱۰۰ کندل اخیر) + تارگت = حرکت اندازه‌گیری‌شده
print("\n--- استراتژی ۳ (جلسه ۱۳): شکست سقف/کف ۱۰۰ کندلی + حرکت اندازه‌گیری‌شده ---")
res = df["high"].rolling(100).max().shift(1).to_numpy()
sup = df["low"].rolling(100).min().shift(1).to_numpy()
rng_hi = res.copy()
rng_lo = sup.copy()
sig3_long, sig3_short = [], []
for i in range(200, len(df)):
    if np.isnan(res[i]):
        continue
    if C[i] > res[i] and C[i - 1] <= res[i - 1]:  # شکست مقاومت
        entry = C[i]
        stop = L[i]  # استاپ زیر کندل شکست
        target = entry + (res[i] - sup[i])  # حرکت اندازه‌گیری‌شده = ارتفاع رنج
        if entry > stop:
            sig3_long.append((i, entry, stop, target, "long"))
    if C[i] < sup[i] and C[i - 1] >= sup[i - 1]:  # شکست حمایت
        entry = C[i]
        stop = H[i]
        target = entry - (res[i] - sup[i])
        if stop > entry:
            sig3_short.append((i, entry, stop, target, "short"))
r3l = run_trades(sig3_long, 1440, "S3 لانگ")
r3s = run_trades(sig3_short, 1440, "S3 شورت")

# ================================================================ استراتژی ۴
# ساختار روزانه: در روند صعودی روزانه (تنکان>کیجون) شکست سقف ۲۰ روزه = لانگ
print("\n--- استراتژی ۴ (جلسه ۱۴): ساختار روزانه + شکست سوینگ، حد سود ۲R ---")
d = df.set_index("timestamp").resample("1D").agg(
    open=("open", "first"), high=("high", "max"), low=("low", "min"), close=("close", "last"))
d = d.dropna().reset_index()
d["tenkan"] = (d["high"].rolling(9).max() + d["low"].rolling(9).min()) / 2
d["kijun"] = (d["high"].rolling(26).max() + d["low"].rolling(26).min()) / 2
d["res20"] = d["high"].rolling(20).max().shift(1)
d["sup20"] = d["low"].rolling(20).min().shift(1)
sig4 = []
for i in range(30, len(d)):
    if np.isnan(d["tenkan"].iloc[i]):
        continue
    if d["close"].iloc[i] > d["res20"].iloc[i] and d["tenkan"].iloc[i] > d["kijun"].iloc[i]:
        entry = d["close"].iloc[i]
        stop = d["sup20"].iloc[i]
        sig4.append((i, entry, stop, entry + 2 * (entry - stop), "long"))
    elif d["close"].iloc[i] < d["sup20"].iloc[i] and d["tenkan"].iloc[i] < d["kijun"].iloc[i]:
        entry = d["close"].iloc[i]
        stop = d["res20"].iloc[i]
        sig4.append((i, entry, stop, entry - 2 * (stop - entry), "short"))
# نتیجه روی دیتای روزانه
DH, DL, DC = d["high"].to_numpy(), d["low"].to_numpy(), d["close"].to_numpy()
wins = losses = timeouts = 0
r_sum = 0.0
for idx, entry, stop, target, direction in sig4:
    end = min(idx + 90, len(d) - 1)
    res_txt, info = None, None
    for i in range(idx + 1, end + 1):
        if direction == "long":
            if DL[i] <= stop:
                res_txt = "loss"; break
            if DH[i] >= target:
                res_txt = "win"; break
        else:
            if DH[i] >= stop:
                res_txt = "loss"; break
            if DL[i] <= target:
                res_txt = "win"; break
    if res_txt == "win":
        wins += 1; r_sum += 2.0
    elif res_txt == "loss":
        losses += 1; r_sum += -1.0
    else:
        timeouts += 1
        exit_px = DC[end]
        r_sum += (exit_px - entry) / (entry - stop) if direction == "long" else (entry - exit_px) / (stop - entry)
n4 = wins + losses + timeouts
wr4 = wins / (wins + losses) * 100 if (wins + losses) else 0
print(f"S4 (روزانه): معاملات={n4} | برد={wins} باخت={losses} تایم‌اوت={timeouts} | "
      f"درصد موفقیت={wr4:.1f}% | میانگین R={r_sum / n4 if n4 else 0:+.3f}")

print("\nنکته: نقطه سر‌به‌سر برای حد سود ۲R برابر ۳۳٫۳٪ است (برد کمتر از آن یعنی ضرر در مجموع).")
print("نتایج قبل از کارمزد/اسپرد است؛ در اسکالپ ۱ دقیقه‌ای کارمزد اثر مهمی دارد.")
