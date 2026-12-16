# -*- coding: utf-8 -*-
"""
فرمول نهایی با درصد برد بالای ۷۰٪ — اعتبارسنجی کامل + تولید سیگنال
قوانین (پیاده‌سازی‌شده):
  شورت روی ۱ ساعته: RSI(2)>90 در حالی که قیمت زیر EMA50 ساعتی
  TP = 1.5×ATR(14) | SL = 2×ATR(14) | پس از +0.5×ATR، حد ضرر به entry+0.25×ATR
  خروج اجباری پس از ۲ روز | فاصله‌ی بین معاملات: ۳۰ دقیقه
"""
import pandas as pd
import numpy as np

DATA = '/tmp/btcdata/btc-market-dashboard-main/BTC_1m_2025_to_8.9.26.csv'
df = pd.read_csv(DATA, parse_dates=['timestamp']).set_index('timestamp').sort_index()
df = df[~df.index.duplicated(keep='first')]

def rsi(s, n):
    d = s.diff()
    up = d.clip(lower=0).ewm(alpha=1/n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1/n, adjust=False).mean()
    return 100 - 100/(1 + up/dn.replace(0, np.nan))

def atr(h, l, c, n):
    tr = pd.concat([h-l, (h-c.shift()).abs(), (l-c.shift()).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1/n, adjust=False).mean()

g = df.resample('1h', label='left', closed='left')
h1, l1, c1 = g['high'].max(), g['low'].min(), g['close'].last()
tf = pd.DataFrame(index=c1.index)
tf['ema50'] = c1.ewm(span=50, adjust=False).mean()
tf['rsi2'] = rsi(c1, 2)
tf['atr'] = atr(h1, l1, c1, 14)
tf = tf.shift(1).reindex(df.index, method='ffill')

close = df['close'].values; high = df['high'].values; low = df['low'].values
N = len(df); ts = df.index

# ---------- سیگنال‌ها ----------
def entries_long():
    return ((tf['rsi2'] < 10) & (df['close'] > tf['ema50'])).values

def entries_short():
    return ((tf['rsi2'] > 90) & (df['close'] < tf['ema50'])).values

# ---------- شبیه‌سازی با تریل ----------
def simulate(mask, side, tp_mult, sl_mult, trigger, lock, max_hold=2880, cooldown=30):
    atrv = tf['atr'].values
    idxs = np.where(mask)[0]
    trades = []; last_exit = -cooldown
    up = side == 'long'
    for i in idxs:
        if i <= last_exit or i >= N-2: continue
        a = atrv[i]
        if not np.isfinite(a) or a <= 0: continue
        e = close[i]
        tp = e + tp_mult*a if up else e - tp_mult*a
        sl0 = e - sl_mult*a if up else e + sl_mult*a
        trig = e + trigger*a if up else e - trigger*a
        sl1 = e + lock*a if up else e - lock*a
        end = min(i+max_hold+1, N)
        hw, lw = high[i+1:end], low[i+1:end]
        hit_tp = hw >= tp if up else hw <= tp
        hit_sl = lw <= sl0 if up else lw >= sl0
        hit_tr = hw >= trig if up else hw <= trig
        tp_i = int(np.argmax(hit_tp)) if hit_tp.any() else 10**9
        sl_i = int(np.argmax(hit_sl)) if hit_sl.any() else 10**9
        tr_i = int(np.argmax(hit_tr)) if hit_tr.any() else 10**9
        if sl_i <= tp_i and sl_i <= tr_i:
            x = i+1+sl_i; px = sl0; res = 'loss'
        elif tp_i <= tr_i:
            x = i+1+tp_i; px = tp; res = 'win'
        elif tr_i < 10**9:
            j = i+1+tr_i
            if (up and low[j] <= sl1) or ((not up) and high[j] >= sl1):
                x = j; px = sl1; res = 'win' if lock > 0 else 'scratch'
            else:
                end2 = min(j+1+max_hold, N)
                hw2, lw2 = high[j+1:end2], low[j+1:end2]
                t2 = hw2 >= tp if up else hw2 <= tp
                s2 = lw2 <= sl1 if up else lw2 >= sl1
                tp2 = int(np.argmax(t2)) if t2.any() else 10**9
                sl2 = int(np.argmax(s2)) if s2.any() else 10**9
                if sl2 <= tp2:
                    x = j+1+sl2; px = sl1; res = 'win' if lock > 0 else 'scratch'
                elif tp2 < 10**9:
                    x = j+1+tp2; px = tp; res = 'win'
                else:
                    x = min(j+max_hold, N-1); px = close[x]; res = 'timeout'
        else:
            x = min(i+max_hold, N-1); px = close[x]; res = 'timeout'
        last_exit = x
        r = (px - e)/(sl_mult*a) * (1 if up else -1)
        fee_r_unit = (e + px)/(sl_mult*a)      # ضرب در fee_side*2 می‌شود
        trades.append(dict(t_in=ts[i], t_out=ts[x], res=res, r=r,
                           fee_unit=fee_r_unit, year=ts[i].year,
                           half=f"{ts[i].year}H{1 if ts[i].month<=6 else 2}",
                           month=ts[i].to_period('M')))
    return trades

def report(trades, name, fee_side):
    if not trades:
        print(f'{name}: بدون معامله'); return
    fr = np.array([t['fee_unit']*fee_side for t in trades])
    rr = np.array([t['r'] for t in trades])
    net = rr - fr
    wins = sum(1 for t in trades if t['res'] == 'win')
    n = len(trades)
    eq = np.cumsum(net)
    dd = float(np.min(eq - np.maximum.accumulate(eq)))
    streak = 0; mx = 0
    for v in net:
        if v < 0: streak += 1; mx = max(mx, streak)
        else: streak = 0
    print(f"\n--- {name} | کارمزد هر طرف {fee_side*100:.3f}% ---")
    print(f"تعداد معامله: {n} | برد: {wins} ({wins/n*100:.1f}٪) | "
          f"میانگین R خالص: {net.mean():+.3f} | مجموع R خالص: {net.sum():+.1f}")
    print(f"بدترین افت سرمایه: {dd:.1f}R | طولانی‌ترین زنجیره‌ی ضرر: {mx}")
    for half in sorted(set(t['half'] for t in trades)):
        idx = [i for i,t in enumerate(trades) if t['half']==half]
        w = sum(1 for i in idx if trades[i]['res']=='win')
        print(f"  {half}: n={len(idx)} برد={w/len(idx)*100:.1f}٪ خالص={net[idx].mean():+.3f}R")
    # CI بوت‌استرپ برای درصد برد
    rng = np.random.default_rng(42)
    outc = np.array([1 if t['res']=='win' else 0 for t in trades])
    boots = [rng.choice(outc, n, replace=True).mean()*100 for _ in range(5000)]
    lo, hi = np.percentile(boots, [2.5, 97.5])
    print(f"فاصله‌ی اطمینان ۹۵٪ درصد برد (بوت‌استرپ): [{lo:.1f}٪ , {hi:.1f}٪]")
    return net

# ---------- اجرای اصلی ----------
SHORT = dict(tp_mult=1.5, sl_mult=2.0, trigger=0.5, lock=0.25)
LONG_MIRROR = dict(tp_mult=1.5, sl_mult=2.0, trigger=0.5, lock=0.25)

tr_s = simulate(entries_short(), 'short', **SHORT)
tr_l = simulate(entries_long(), 'long', **LONG_MIRROR)

for fee in (0.0002, 0.0005):
    report(tr_s, 'فرمول اصلی: شورت RSI2>90 زیر EMA50 ساعتی', fee)
for fee in (0.0002, 0.0005):
    report(tr_l, 'نسخه‌ی آینه‌ای: لانگ RSI2<10 بالای EMA50 ساعتی', fee)

# ---------- پایداری پارامترها ----------
print('\n=== پایداری پارامترها (شورت، کارمزد ۰٫۰۲٪ هر طرف) ===')
print(f"{'TP':>5} {'SL':>5} {'تریل':>12} | {'n':>5} {'برد%':>6} {'خالصR':>7}")
for tp in (1.25, 1.5, 1.75):
    for sl in (1.75, 2.0, 2.25):
        for trig, lock in ((0.4, 0.2), (0.5, 0.25), (0.6, 0.3)):
            tr = simulate(entries_short(), 'short', tp, sl, trig, lock)
            if not tr: continue
            fr = np.array([t['fee_unit']*0.0002 for t in tr])
            rr = np.array([t['r'] for t in tr])
            w = sum(1 for t in tr if t['res']=='win')/len(tr)*100
            print(f"{tp:5.2f} {sl:5.2f} {str(trig)+'+'+str(lock):>12} | {len(tr):5d} {w:6.1f} {(rr-fr).mean():+7.3f}")

# ---------- آخرین وضعیت ----------
print('\n=== آخرین وضعیت (پایان دیتا: 2026-12-15 23:59) ===')
last = df.iloc[-1]
print(f"قیمت: {last['close']:.2f} | EMA50 ساعتی: {tf['ema50'].iloc[-1]:.2f} | "
      f"RSI(2) ساعتی: {tf['rsi2'].iloc[-1]:.1f} | ATR ساعتی: {tf['atr'].iloc[-1]:.2f}")
sig = 'شورت (سیگنال فعال)' if entries_short()[-1] else ('لانگ (سیگنال فعال)' if entries_long()[-1] else 'بدون سیگنال')
print(f"وضعیت فرمول: {sig}")
last_short = np.where(entries_short())[0]
if len(last_short):
    i = last_short[-1]
    print(f"آخرین سیگنال شورت: {ts[i]} با قیمت {close[i]:.2f}")
