# -*- coding: utf-8 -*-
"""
جستجوی گسترش‌یافته: فرمول با درصد برد بالای ۷۰٪
- تایم‌فریم‌های 5m/15m/1h
- نسبت‌های کوچک‌تر TP/SL برای افزایش درصد برد
- خروج «هدف میانه‌ی باند بولینگر» برای بازگشت میانگین
- فاصله‌ی خنک‌سازی بین معاملات
- دو سناریوی کارمزد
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

def build_tf(rule):
    g = df.resample(rule, label='left', closed='left')
    h, l, c = g['high'].max(), g['low'].min(), g['close'].last()
    out = pd.DataFrame(index=c.index)
    out['ema50'] = c.ewm(span=50, adjust=False).mean()
    out['ema200'] = c.ewm(span=200, adjust=False).mean()
    out['rsi2'] = rsi(c, 2)
    out['atr'] = atr(h, l, c, 14)
    out['bb_mid'] = c.rolling(20).mean()
    out['bb_sd'] = c.rolling(20).std()
    out['bb_lo'] = out['bb_mid'] - 2*out['bb_sd']
    out['bb_hi'] = out['bb_mid'] + 2*out['bb_sd']
    return out.shift(1)

tf5 = build_tf('5min').reindex(df.index, method='ffill')
tf15 = build_tf('15min').reindex(df.index, method='ffill')
tf60 = build_tf('1h').reindex(df.index, method='ffill')

tenkan = (df['high'].rolling(9).max() + df['low'].rolling(9).min())/2
kijun1 = (df['high'].rolling(26).max() + df['low'].rolling(26).min())/2
cross_up = ((tenkan > kijun1) & (tenkan.shift(1) <= kijun1.shift(1))).values
cross_dn = ((tenkan < kijun1) & (tenkan.shift(1) >= kijun1.shift(1))).values

close = df['close'].values; high = df['high'].values; low = df['low'].values
N = len(df); year = df.index.year.values

def simulate(entry_mask, side, tp_mult, sl_mult, atrv, target_px=None,
             max_hold=2880, cooldown=15):
    """tp_mult<0 یا target_px داده‌شده → هدف قیمتی تعیین‌شده. هم‌زمانی TP/SL = ضرر."""
    atrv = np.asarray(atrv, dtype=float)
    idxs = np.where(entry_mask)[0]
    trades = []; last_exit = -cooldown
    for i in idxs:
        if i <= last_exit or i >= N - 2: continue
        a = atrv[i]
        if not np.isfinite(a) or a <= 0: continue
        e = close[i]
        if target_px is not None:
            t = target_px[i]
            if not np.isfinite(t) or t == e: continue
            tp = t
            sl = e - sl_mult * a if side == 'long' else e + sl_mult * a
            if (side == 'long' and tp <= e) or (side == 'short' and tp >= e): continue
        else:
            tp = e + tp_mult * a if side == 'long' else e - tp_mult * a
            sl = e - sl_mult * a if side == 'long' else e + sl_mult * a
        end = min(i + max_hold + 1, N)
        hw, lw = high[i+1:end], low[i+1:end]
        hit_tp = (hw >= tp) if side == 'long' else (hw <= tp)
        hit_sl = (lw <= sl) if side == 'long' else (lw >= sl)
        tp_i = int(np.argmax(hit_tp)) if hit_tp.any() else 10**9
        sl_i = int(np.argmax(hit_sl)) if hit_sl.any() else 10**9
        if tp_i == 10**9 and sl_i == 10**9:
            x = min(i + max_hold, N-1); px_exit = close[x]
            r_gross = (px_exit - e)/(sl_mult*a) * (1 if side=='long' else -1); res = 'timeout'
        elif sl_i <= tp_i:
            x = i+1+sl_i; px_exit = sl; r_gross = -1.0; res = 'loss'
        else:
            x = i+1+tp_i; px_exit = tp
            r_gross = (tp - e)/(sl_mult*a) * (1 if side=='long' else -1); res = 'win'
        last_exit = x
        fee_r = 0.0005*(e + px_exit)/(sl_mult*a)   # 0.05% هر طرف مبنا؛ بعداً مقیاس می‌شود
        trades.append((res, r_gross, fee_r, year[i]))
    return trades

def stats(trades, fee_side):
    if not trades: return None
    scale = fee_side/0.0005
    def block(rs):
        if not rs: return None
        n = len(rs); wins = sum(1 for r in rs if r[0]=='win')
        return n, wins/n*100, float(np.mean([r[1] for r in rs])), float(np.mean([r[1]-r[2]*scale for r in rs]))
    return {'all': block(trades),
            '25': block([r for r in trades if r[3]==2025]),
            '26': block([r for r in trades if r[3]==2026])}

tfs = {'5m': tf5, '15m': tf15, '1h': tf60}

families = []
# کراس ایچیموکو + روند
for tname, t in (('15m', tf15), ('1h', tf60)):
    up, dn = (df['close']>t['ema50']).values, (df['close']<t['ema50']).values
    families.append((f'TK-cross+روند EMA50/{tname}', 'long', cross_up & up, tname))
    families.append((f'TK-cross+روند EMA50/{tname}', 'short', cross_dn & dn, tname))
# RSI2 بازگشت میانگین
for tname, t in (('5m', tf5), ('15m', tf15), ('1h', tf60)):
    families.append((f'RSI2<5/{tname}', 'long', (t['rsi2']<5).values, tname))
    families.append((f'RSI2>95/{tname}', 'short', (t['rsi2']>95).values, tname))
    families.append((f'RSI2<10/{tname}', 'long', (t['rsi2']<10).values, tname))
    families.append((f'RSI2>90/{tname}', 'short', (t['rsi2']>90).values, tname))
# RSI2 + روند
for tname, t in (('15m', tf15), ('1h', tf60)):
    up, dn = (df['close']>t['ema50']).values, (df['close']<t['ema50']).values
    families.append((f'RSI2<10+بالای EMA50/{tname}', 'long', (t['rsi2']<10).values & up, tname))
    families.append((f'RSI2>90+زیر EMA50/{tname}', 'short', (t['rsi2']>90).values & dn, tname))
# بولینگر
for tname, t in (('5m', tf5), ('15m', tf15), ('1h', tf60)):
    families.append((f'زیر باند بولینگر/{tname}', 'long', (df['close']<t['bb_lo']).values, tname))
    families.append((f'بالای باند بولینگر/{tname}', 'short', (df['close']>t['bb_hi']).values, tname))
# ترکیبی RSI2 + بولینگر
for tname, t in (('15m', tf15), ('1h', tf60)):
    families.append((f'RSI2<10+زیر باند/{tname}', 'long',
                     (t['rsi2']<10).values & (df['close']<t['bb_lo']).values, tname))
    families.append((f'RSI2>90+بالای باند/{tname}', 'short',
                     (t['rsi2']>90).values & (df['close']>t['bb_hi']).values, tname))

exits = [(0.25,1.0),(0.35,1.0),(0.5,1.0),(0.35,1.5),(0.5,1.5),(0.5,2.0),
         (0.75,1.5),(0.75,2.0),(1.0,2.0),(1.5,3.0)]

results = []
for name, side, mask, tf in families:
    t = tfs[tf]; atrv = t['atr'].values
    for tp, sl in exits:
        tr = simulate(mask, side, tp, sl, atrv, cooldown=15)
        st = stats(tr, 0.0002)
        if not st or not st['26'] or st['26'][0] < 100: continue
        results.append(dict(family=name, side=side, tf=tf, exit=f'TP{tp}/SL{sl}',
            n26=st['26'][0], win26=st['26'][1], net26=st['26'][3],
            n25=st['25'][0] if st['25'] else 0, win25=st['25'][1] if st['25'] else np.nan,
            net25=st['25'][3] if st['25'] else np.nan,
            nall=st['all'][0], winall=st['all'][1], netall=st['all'][3]))
    # خروج هدف میانه‌ی باند بولینگر برای بازگشت میانگین
    if 'بولینگر' in name or 'RSI2' in name:
        for sl in (1.5, 2.0, 2.5):
            target = (t['bb_mid'] if side=='long' else t['bb_mid']).values
            tr = simulate(mask, side, 0, sl, atrv, target_px=target, cooldown=15)
            st = stats(tr, 0.0002)
            if not st or not st['26'] or st['26'][0] < 100: continue
            results.append(dict(family=name, side=side, tf=tf, exit=f'BBmid/SL{sl}',
                n26=st['26'][0], win26=st['26'][1], net26=st['26'][3],
                n25=st['25'][0] if st['25'] else 0, win25=st['25'][1] if st['25'] else np.nan,
                net25=st['25'][3] if st['25'] else np.nan,
                nall=st['all'][0], winall=st['all'][1], netall=st['all'][3]))

res = pd.DataFrame(results).sort_values('win26', ascending=False)
res.to_csv('/home/user/jadouye-adad/backtest/formula_sweep_v2.csv', index=False)

pd.set_option('display.width', 250); pd.set_option('display.max_columns', 20)
fm = {'winall':'{:.1f}'.format,'win25':'{:.1f}'.format,'win26':'{:.1f}'.format,
      'netall':'{:.3f}'.format,'net25':'{:.3f}'.format,'net26':'{:.3f}'.format}

print('=== بالاترین درصد برد ۲۰۲۶ (آزمون) — صرف‌نظر از سود ===')
print(res.head(20).to_string(index=False, formatters=fm))

print('\n=== بالای ۷۰٪ برد در ۲۰۲۶ و ۲۰۲۵ هر دو ===')
q = res[(res.win26>=70)&(res.win25>=70)]
print(q.head(20).to_string(index=False, formatters=fm))

print('\n=== بالای ۷۰٪ برد ۲۰۲۶ + سود خالص مثبت (کارمزد ۰٫۰۲٪ هر طرف) ===')
q = res[(res.win26>=70)&(res.net26>0)]
print(q.head(20).to_string(index=False, formatters=fm))

print('\n=== بهترین سود خالص ۲۰۲۶ ===')
print(res[res.net26>0].sort_values('net26',ascending=False).head(15).to_string(index=False, formatters=fm))
print(f'\nتعداد ترکیب‌های تست‌شده: {len(res)}')
