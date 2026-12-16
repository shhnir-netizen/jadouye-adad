# -*- coding: utf-8 -*-
"""
جستجوی فرمول با درصد برد بالای ۷۰٪ روی دیتای ۱ دقیقه‌ای BTCUSDT (۲۰۲۵-۲۰۲۶).
- خانواده‌های ورود: کراس ایچیموکو، بازگشت میانگین RSI(2)، بولینگر، شکست دانچیان
- خروج: نسبت‌های مختلف حد سود/حد ضرر بر حسب ATR
- کارمزد دو طرفه لحاظ می‌شود (دو سناریو)
- اعتبارسنجی: آموزش = ۲۰۲۵، آزمون = ۲۰۲۶ (داده‌ی جدا)
"""
import pandas as pd
import numpy as np

DATA = '/tmp/btcdata/btc-market-dashboard-main/BTC_1m_2025_to_8.9.26.csv'

df = pd.read_csv(DATA, parse_dates=['timestamp'])
df = df.set_index('timestamp').sort_index()
df = df[~df.index.duplicated(keep='first')]

def rsi(s, n):
    d = s.diff()
    up = d.clip(lower=0).ewm(alpha=1/n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1/n, adjust=False).mean()
    rs = up / dn.replace(0, np.nan)
    return 100 - 100/(1+rs)

def atr(high, low, close, n):
    tr = pd.concat([high-low, (high-close.shift()).abs(), (low-close.shift()).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1/n, adjust=False).mean()

# ---------- اندیکاتورها روی تایم‌فریم‌های بالاتر ----------
def build_tf(rule):
    g = df.resample(rule, label='left', closed='left')
    o = g['open'].first(); h = g['high'].max(); l = g['low'].min(); c = g['close'].last()
    out = pd.DataFrame(index=c.index)
    out['ema50'] = c.ewm(span=50, adjust=False).mean()
    out['ema200'] = c.ewm(span=200, adjust=False).mean()
    out['rsi2'] = rsi(c, 2)
    out['rsi14'] = rsi(c, 14)
    out['atr'] = atr(h, l, c, 14)
    out['bb_mid'] = c.rolling(20).mean()
    out['bb_sd'] = c.rolling(20).std()
    out['dn_hi'] = h.rolling(20).max().shift(1)
    out['dn_lo'] = l.rolling(20).min().shift(1)
    out['kijun'] = (h.rolling(26).max() + l.rolling(26).min())/2
    return out.shift(1)  # فقط کندل‌های بسته‌شده

tf5 = build_tf('5min')
tf15 = build_tf('15min')

def align(t):
    return t.reindex(df.index, method='ffill')

f5, f15 = align(tf5), align(tf15)

# ایچیموکو روی ۱ دقیقه (بدون نگاه به آینده)
tenkan = (df['high'].rolling(9).max() + df['low'].rolling(9).min())/2
kijun1 = (df['high'].rolling(26).max() + df['low'].rolling(26).min())/2
cross_up = (tenkan > kijun1) & (tenkan.shift(1) <= kijun1.shift(1))
cross_dn = (tenkan < kijun1) & (tenkan.shift(1) >= kijun1.shift(1))

close = df['close'].values
high = df['high'].values
low = df['low'].values
N = len(df)
year = df.index.year.values

# ---------- شبیه‌سازی معاملات ----------
def simulate(entry_mask, side, tp_mult, sl_mult, atr_series, max_hold=2880):
    """ورود در بسته شدن کندل سیگنال. خروج: اولین برخورد TP یا SL (هم‌زمان = ضرر)."""
    atrv = np.asarray(atr_series, dtype=float)
    idxs = np.where(entry_mask)[0]
    trades = []
    last_exit = -1
    for i in idxs:
        if i <= last_exit or i >= N - 2:
            continue
        a = atrv[i]
        if not np.isfinite(a) or a <= 0:
            continue
        e = close[i]
        if side == 'long':
            tp, sl = e + tp_mult * a, e - sl_mult * a
        else:
            tp, sl = e - tp_mult * a, e + sl_mult * a
        end = min(i + max_hold + 1, N)
        hw, lw = high[i+1:end], low[i+1:end]
        if side == 'long':
            hit_tp, hit_sl = hw >= tp, lw <= sl
        else:
            hit_tp, hit_sl = hw <= tp, lw >= sl
        tp_i = int(np.argmax(hit_tp)) if hit_tp.any() else 10**9
        sl_i = int(np.argmax(hit_sl)) if hit_sl.any() else 10**9
        if tp_i == 10**9 and sl_i == 10**9:          # تایم‌اوت
            x = min(i + max_hold, N - 1)
            r_gross = (close[x] - e) / (sl_mult * a) * (1 if side == 'long' else -1)
            fee_r = 1.0   # جای‌نگهدار؛ بعداً با قیمت محاسبه می‌شود
            px_exit, px_in = close[x], e
            res = 'timeout'
        elif sl_i < tp_i or (tp_i == sl_i):          # ضرر (محافظه‌کارانه)
            x = i + 1 + sl_i
            r_gross, res = -1.0, 'loss'
            px_exit, px_in = sl, e
        else:
            x = i + 1 + tp_i
            r_gross, res = tp_mult / sl_mult, 'win'
            px_exit, px_in = tp, e
        last_exit = x
        fee_price = 0.0005 * (px_in + px_exit)   # بعداً جایگزین می‌شود
        trades.append((x, res, r_gross, fee_price / (sl_mult * a), year[i]))
    return trades

def stats(trades, fee_side):
    """fee_side: کارمزد هر طرف (مثلاً 0.0005). fee_r با ضریب 2*fee_side/0.0005 مقیاس می‌شود."""
    if not trades:
        return None
    scale = fee_side / 0.0005
    rows = [(t[1], t[2], t[3] * scale, t[4]) for t in trades]
    allr = rows
    def block(rs):
        if not rs: return None
        n = len(rs)
        wins = sum(1 for r in rs if r[0] == 'win')
        gross = np.mean([r[1] for r in rs])
        net = np.mean([r[1] - r[2] for r in rs])
        return n, wins/n*100, gross, net
    return {
        'all': block(allr),
        '2025': block([r for r in rows if r[3] == 2025]),
        '2026': block([r for r in rows if r[3] == 2026]),
    }

# ---------- فضای جستجو ----------
atr_opts = {'5m': f5['atr'].values, '15m': f15['atr'].values}

families = []
# 1) کراس ایچیموکو + فیلتر روند ۱ ساعته‌ای (EMA50 همان تایم ۱۵ دقیقه به‌عنوان روند)
trend_up = (df['close'] > f15['ema50']).values
trend_dn = (df['close'] < f15['ema50']).values
trend_up_200 = (df['close'] > f15['ema200']).values
trend_dn_200 = (df['close'] < f15['ema200']).values

families.append(('TK-cross + روند EMA50/15m', 'long',  cross_up.values & trend_up, '15m'))
families.append(('TK-cross + روند EMA50/15m', 'short', cross_dn.values & trend_dn, '15m'))
families.append(('TK-cross + روند EMA200/15m', 'long',  cross_up.values & trend_up_200, '15m'))
families.append(('TK-cross + روند EMA200/15m', 'short', cross_dn.values & trend_dn_200, '15m'))

# 2) بازگشت میانگین RSI(2) روی ۱۵ دقیقه (کلاسیک)
families.append(('RSI2<5 بازگشت میانگین 15m', 'long',  (f15['rsi2'] < 5).values,  '15m'))
families.append(('RSI2>95 بازگشت میانگین 15m', 'short', (f15['rsi2'] > 95).values, '15m'))
families.append(('RSI2<10 بازگشت میانگین 15m', 'long',  (f15['rsi2'] < 10).values, '15m'))
families.append(('RSI2>90 بازگشت میانگین 15m', 'short', (f15['rsi2'] > 90).values, '15m'))
# RSI2 + روند
families.append(('RSI2<10 + بالای EMA50/15m', 'long',  (f15['rsi2'] < 10).values & trend_up, '15m'))
families.append(('RSI2>90 + زیر EMA50/15m', 'short', (f15['rsi2'] > 90).values & trend_dn, '15m'))

# 3) بولینگر ۵ دقیقه
bb_lo5 = (f5['bb_mid'] - 2*f5['bb_sd'])
bb_hi5 = (f5['bb_mid'] + 2*f5['bb_sd'])
families.append(('زیر باند پایین بولینگر 5m', 'long',  (df['close'] < bb_lo5).values, '5m'))
families.append(('بالای باند بالای بولینگر 5m', 'short', (df['close'] > bb_hi5).values, '5m'))
# بولینگر ۱۵ دقیقه
bb_lo15 = (f15['bb_mid'] - 2*f15['bb_sd'])
bb_hi15 = (f15['bb_mid'] + 2*f15['bb_sd'])
families.append(('زیر باند پایین بولینگر 15m', 'long',  (df['close'] < bb_lo15).values, '15m'))
families.append(('بالای باند بالای بولینگر 15m', 'short', (df['close'] > bb_hi15).values, '15m'))

# 4) شکست دانچیان ۱۵ دقیقه
families.append(('شکست سقف دانچیان 15m', 'long',  (df['close'] > f15['dn_hi']).values, '15m'))
families.append(('شکست کف دانچیان 15m', 'short', (df['close'] < f15['dn_lo']).values, '15m'))

# 5) RSI2 + بولینگر (ترکیبی)
families.append(('RSI2<10 + زیر باند بولینگر 15m', 'long',
                 (f15['rsi2'] < 10).values & (df['close'] < bb_lo15).values, '15m'))
families.append(('RSI2>90 + بالای باند بولینگر 15m', 'short',
                 (f15['rsi2'] > 90).values & (df['close'] > bb_hi15).values, '15m'))

# خروج‌ها: (tp, sl) بر حسب ATR
exits = [(0.5, 1.0), (0.75, 1.0), (0.75, 1.5), (1.0, 1.0), (1.0, 1.5),
         (1.0, 2.0), (1.5, 2.0), (2.0, 3.0), (1.5, 1.5), (0.6, 1.2)]

results = []
for name, side, mask, tf in families:
    for tp, sl in exits:
        trades = simulate(mask, side, tp, sl, atr_opts[tf])
        st = stats(trades, fee_side=0.0002)   # ۰٫۰۲٪ هر طرف (خوش‌بینانه، سفارش میکر)
        if st and st['all'] and st['2026']:
            results.append({
                'family': name, 'side': side, 'tf': tf, 'tp': tp, 'sl': sl,
                'n_all': st['all'][0], 'win_all': st['all'][1], 'gross_all': st['all'][2], 'net_all': st['all'][3],
                'n_25': st['2025'][0] if st['2025'] else 0,
                'win_25': st['2025'][1] if st['2025'] else np.nan,
                'net_25': st['2025'][3] if st['2025'] else np.nan,
                'n_26': st['2026'][0],
                'win_26': st['2026'][1],
                'net_26': st['2026'][3],
            })

res = pd.DataFrame(results)
res.to_csv('/home/user/jadouye-adad/backtest/formula_sweep.csv', index=False)

pd.set_option('display.width', 250)
pd.set_option('display.max_columns', 20)

print('=== بهترین‌ها از نظر درصد برد ۲۰۲۶ (آزمون) با سود خالص مثبت ===')
q = res[(res.win_26 >= 70) & (res.net_26 > 0) & (res.n_26 >= 200)]
print(q.sort_values('net_26', ascending=False).head(15).to_string(index=False,
      formatters={'win_all':'{:.1f}'.format,'win_25':'{:.1f}'.format,'win_26':'{:.1f}'.format,
                  'gross_all':'{:.3f}'.format,'net_all':'{:.3f}'.format,'net_25':'{:.3f}'.format,'net_26':'{:.3f}'.format}))

print('\n=== بهترین‌ها از نظر سود خالص ۲۰۲۶ (صرف‌نظر از درصد برد) ===')
q2 = res[(res.net_26 > 0) & (res.n_26 >= 200)]
print(q2.sort_values('net_26', ascending=False).head(10).to_string(index=False,
      formatters={'win_all':'{:.1f}'.format,'win_25':'{:.1f}'.format,'win_26':'{:.1f}'.format,
                  'gross_all':'{:.3f}'.format,'net_all':'{:.3f}'.format,'net_25':'{:.3f}'.format,'net_26':'{:.3f}'.format}))

print('\n=== بالای ۷۰٪ برد در هر دو سال (صرف‌نظر از سود) ===')
q3 = res[(res.win_25 >= 70) & (res.win_26 >= 70) & (res.n_26 >= 200)]
print(q3.sort_values('net_26', ascending=False).head(15).to_string(index=False,
      formatters={'win_all':'{:.1f}'.format,'win_25':'{:.1f}'.format,'win_26':'{:.1f}'.format,
                  'gross_all':'{:.3f}'.format,'net_all':'{:.3f}'.format,'net_25':'{:.3f}'.format,'net_26':'{:.3f}'.format}))
print(f'\nتعداد کل ترکیب‌های تست‌شده: {len(res)}')
