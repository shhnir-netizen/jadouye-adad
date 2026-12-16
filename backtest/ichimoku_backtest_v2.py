# -*- coding: utf-8 -*-
"""
بک‌تست نسخه ۲ — اصلاحات:
  - محاسبه R واقعی برای S3 (تارگت/استاپ متغیر)
  - کف دوتایی برجسته‌تر (فرکتال n=15، تلورانس ۰٫۱٪، قله میانی ≥ ۰٫۳٪، نزدیک حمایت)
  - تفکیک نتایج ۲۰۲۵ و ۲۰۲۶
"""
import numpy as np
import pandas as pd

DATA = "/tmp/btcdata/btc-market-dashboard-main/BTC_1m_2025_to_8.9.26.csv"
df = pd.read_csv(DATA, parse_dates=["timestamp"])
df = df.sort_values("timestamp").drop_duplicates("timestamp").reset_index(drop=True)
print(f"دیتا: {len(df):,} کندل | {df.timestamp.iloc[0]} تا {df.timestamp.iloc[-1]}")

H, L, C = df["high"].to_numpy(), df["low"].to_numpy(), df["close"].to_numpy()
years = df["timestamp"].dt.year.to_numpy()

tenkan = (df["high"].rolling(9).max() + df["low"].rolling(9).min()) / 2
kijun = (df["high"].rolling(26).max() + df["low"].rolling(26).min()) / 2
span_a = ((tenkan + kijun) / 2).shift(26)
span_b = ((df["high"].rolling(52).max() + df["low"].rolling(52).min()) / 2).shift(26)
cloud_top = pd.concat([span_a, span_b], axis=1).max(axis=1)
cloud_bot = pd.concat([span_a, span_b], axis=1).min(axis=1)
T, K = tenkan.to_numpy(), kijun.to_numpy()
CT, CB = cloud_top.to_numpy(), cloud_bot.to_numpy()

cross_up = np.zeros(len(df), bool)
cross_dn = np.zeros(len(df), bool)
cross_up[1:] = (T[:-1] <= K[:-1]) & (T[1:] > K[1:])
cross_dn[1:] = (T[:-1] >= K[:-1]) & (T[1:] < K[1:])


def simulate(signals, max_bars):
    """برگرداندن لیست نتایج: (year, 'win'/'loss'/'timeout', R)"""
    out = []
    for idx, entry, stop, target, direction in signals:
        risk = abs(entry - stop)
        if risk <= 0:
            continue
        end = min(idx + max_bars, len(df) - 1)
        res, r = "timeout", None
        for i in range(idx + 1, end + 1):
            if direction == "long":
                if L[i] <= stop:
                    res, r = "loss", -1.0
                    break
                if H[i] >= target:
                    res, r = "win", (target - entry) / risk
                    break
            else:
                if H[i] >= stop:
                    res, r = "loss", -1.0
                    break
                if L[i] <= target:
                    res, r = "win", (entry - target) / risk
                    break
        if res == "timeout":
            r = (C[end] - entry) / risk if direction == "long" else (entry - C[end]) / risk
        out.append((years[idx], res, r))
    return out


def report(label, results):
    for yr in (2025, 2026, "all"):
        sub = [x for x in results if yr == "all" or x[0] == yr]
        if not sub:
            continue
        w = sum(1 for x in sub if x[1] == "win")
        l = sum(1 for x in sub if x[1] == "loss")
        t = sum(1 for x in sub if x[1] == "timeout")
        n = len(sub)
        wr = w / (w + l) * 100 if (w + l) else 0
        exp = sum(x[2] for x in sub) / n
        tag = "همه" if yr == "all" else str(yr)
        print(f"  {label} [{tag}]: n={n} برد={w} باخت={l} تایم‌اوت={t} | موفقیت={wr:.1f}% | میانگین R={exp:+.3f}")


# ================================================================ S1 دقیق‌تر
print("\n--- S1: کف دوتایی برجسته + کراس، حد سود ۲R ---")
N = 15  # فرکتال بزرگ‌تر = سوینگ‌های برجسته‌تر
roll_min = df["low"].rolling(2 * N + 1, center=True).min().to_numpy()
roll_max = df["high"].rolling(2 * N + 1, center=True).max().to_numpy()
sw_lows = [(i + N, L[i]) for i in np.where(L == roll_min)[0] if i + N < len(df)]
sw_highs = [(i + N, H[i]) for i in np.where(H == roll_max)[0] if i + N < len(df)]
support500 = df["low"].rolling(500).min().to_numpy()  # حمایت: کف ۵۰۰ کندل اخیر

sig1l, sig1s = [], []
for j in range(len(sw_lows) - 1):
    (a, p1), (b, p2) = sw_lows[j], sw_lows[j + 1]
    if not (20 <= b - a <= 300):
        continue
    if abs(p2 - p1) / p1 > 0.001:  # دره‌ها شبیه هم (≤۰٫۱٪)
        continue
    if H[a:b + 1].max() < max(p1, p2) * 1.003:  # قله میانی ≥ ۰٫۳٪
        continue
    if p2 > support500[b] * 1.002:  # نزدیک حمایت (کف ۵۰۰ کندل اخیر)
        continue
    for i in range(b + 1, min(b + 101, len(df))):
        if cross_up[i] and C[i] > p2:
            entry, stop = C[i], p2 * 0.9995
            if entry > stop:
                sig1l.append((i, entry, stop, entry + 2 * (entry - stop), "long"))
            break
for j in range(len(sw_highs) - 1):
    (a, p1), (b, p2) = sw_highs[j], sw_highs[j + 1]
    if not (20 <= b - a <= 300):
        continue
    if abs(p2 - p1) / p1 > 0.001:
        continue
    if L[a:b + 1].min() > min(p1, p2) * 0.997:
        continue
    for i in range(b + 1, min(b + 101, len(df))):
        if cross_dn[i] and C[i] < p2:
            entry, stop = C[i], p2 * 1.0005
            if stop > entry:
                sig1s.append((i, entry, stop, entry - 2 * (stop - entry), "short"))
            break
report("S1 لانگ", simulate(sig1l, 1440))
report("S1 شورت", simulate(sig1s, 1440))

# مبنا: همان کراس‌ها بدون فیلتر
base = [(i, C[i], C[i] * 0.999, C[i] * 1.002, "long") for i in np.where(cross_up)[0] if not np.isnan(T[i])]
report("مبنا کراس تنها", simulate(base, 1440))

# ================================================================ S2
print("\n--- S2: کراس + فیلتر ابر، حد سود ۲R ---")
sig2l, sig2s = [], []
for i in np.where(cross_up)[0]:
    if np.isnan(CT[i]) or C[i] > CT[i] and CB[i] < C[i] * 0.999:
        if not np.isnan(CT[i]) and C[i] > CT[i] and CB[i] < C[i] * 0.999:
            sig2l.append((i, C[i], CB[i], C[i] + 2 * (C[i] - CB[i]), "long"))
for i in np.where(cross_dn)[0]:
    if not np.isnan(CB[i]) and C[i] < CB[i] and CT[i] > C[i] * 1.001:
        sig2s.append((i, C[i], CT[i], C[i] - 2 * (CT[i] - C[i]), "short"))
report("S2 لانگ", simulate(sig2l, 1440))
report("S2 شورت", simulate(sig2s, 1440))

# ================================================================ S3 (R واقعی)
print("\n--- S3: شکست سقف/کف ۱۰۰ کندلی + حرکت اندازه‌گیری‌شده (R واقعی) ---")
res = df["high"].rolling(100).max().shift(1).to_numpy()
sup = df["low"].rolling(100).min().shift(1).to_numpy()
sig3l, sig3s = [], []
for i in range(200, len(df)):
    if np.isnan(res[i]):
        continue
    if C[i] > res[i] and C[i - 1] <= res[i - 1]:
        entry, stop = C[i], L[i]
        if entry > stop:
            sig3l.append((i, entry, stop, entry + (res[i] - sup[i]), "long"))
    if C[i] < sup[i] and C[i - 1] >= sup[i - 1]:
        entry, stop = C[i], H[i]
        if stop > entry:
            sig3s.append((i, entry, stop, entry - (res[i] - sup[i]), "short"))
report("S3 لانگ", simulate(sig3l, 1440))
report("S3 شورت", simulate(sig3s, 1440))

# ================================================================ S4 روزانه
print("\n--- S4: ساختار روزانه + شکست سوینگ، حد سود ۲R ---")
d = df.set_index("timestamp").resample("1D").agg(
    open=("open", "first"), high=("high", "max"), low=("low", "min"), close=("close", "last")).dropna().reset_index()
d["tenkan"] = (d["high"].rolling(9).max() + d["low"].rolling(9).min()) / 2
d["kijun"] = (d["high"].rolling(26).max() + d["low"].rolling(26).min()) / 2
d["res20"] = d["high"].rolling(20).max().shift(1)
d["sup20"] = d["low"].rolling(20).min().shift(1)
DH, DL, DC = d["high"].to_numpy(), d["low"].to_numpy(), d["close"].to_numpy()
dyears = d["timestamp"].dt.year.to_numpy()
sig4 = []
for i in range(30, len(d)):
    if np.isnan(d["tenkan"].iloc[i]):
        continue
    if d["close"].iloc[i] > d["res20"].iloc[i] and d["tenkan"].iloc[i] > d["kijun"].iloc[i]:
        e, s = d["close"].iloc[i], d["sup20"].iloc[i]
        sig4.append((i, e, s, e + 2 * (e - s), "long"))
    elif d["close"].iloc[i] < d["sup20"].iloc[i] and d["tenkan"].iloc[i] < d["kijun"].iloc[i]:
        e, s = d["close"].iloc[i], d["res20"].iloc[i]
        sig4.append((i, e, s, e - 2 * (s - e), "short"))
out4 = []
for idx, entry, stop, target, direction in sig4:
    risk = abs(entry - stop)
    end = min(idx + 90, len(d) - 1)
    res_txt, r = "timeout", None
    for i in range(idx + 1, end + 1):
        if direction == "long":
            if DL[i] <= stop:
                res_txt, r = "loss", -1.0; break
            if DH[i] >= target:
                res_txt, r = "win", 2.0; break
        else:
            if DH[i] >= stop:
                res_txt, r = "loss", -1.0; break
            if DL[i] <= target:
                res_txt, r = "win", 2.0; break
    if res_txt == "timeout":
        r = (DC[end] - entry) / risk if direction == "long" else (entry - DC[end]) / risk
    out4.append((dyears[idx], res_txt, r))
report("S4", out4)

print("\nنقطه سر‌به‌سر برای ۲R = ۳۳٫۳٪ | نتایج قبل از کارمزد است.")
