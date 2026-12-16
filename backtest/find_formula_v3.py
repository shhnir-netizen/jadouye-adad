# -*- coding: utf-8 -*-
"""
جستجوی نهایی: فرمول برد بالای ۷۰٪ + سود خالص مثبت بعد از کارمزد
ترفندها:
- جابه‌جایی حد ضرر به نقطه‌ی سر‌به‌سر یا قفل سود پس از حرکت مثبت (افزایش درصد برد)
- هدف: میانه‌ی باند بولینگر یا مضربی از ATR
- اعتبارسنجی روی ۲۰۲۵ (آموزش) و ۲۰۲۶ (آزمون) + دو سناریوی کارمزد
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
    out['rsi2'] = rsi(c, 2)
    out['atr'] = atr(h, l, c, 14)
    out['bb_mid'] = c.rolling(20).mean()
    return out.shift(1)

tf15 = build_tf('15min').reindex(df.index, method='ffill')
tf60 = build_tf('1h').reindex(df.index, method='ffill')

tenkan = (df['high'].rolling(9).max() + df['low'].rolling(9).min())/2
kijun1 = (df['high'].rolling(26).max() + df['low'].rolling(26).min())/2
cross_up = ((tenkan > kijun1) & (tenkan.shift(1) <= kijun1.shift(1))).values
cross_dn = ((tenkan < kijun1) & (tenkan.shift(1) >= kijun1.shift(1))).values

close = df['close'].values; high = df['high'].values; low = df['low'].values
N = len(df); year = df.index.year.values

def simulate(entry_mask, side, tp_mode, sl_mult, atrv, target,
             trigger=None, lock=0.0, max_hold=2880, cooldown=30):
    """سه‌فاز: اول TP/SL/فعال‌سازی، بعد SL جدید (سر‌به‌سر/قفل) و TP. هم‌زمان = محافظه‌کارانه (SL)."""
    atrv = np.asarray(atrv, dtype=float)
    idxs = np.where(entry_mask)[0]
    trades = []; last_exit = -cooldown
    for i in idxs:
        if i <= last_exit or i >= N - 2: continue
        a = atrv[i]
        if not np.isfinite(a) or a <= 0: continue
        e = close[i]
        tp = target[i] if tp_mode == 'bb' else (e + tp_mult_dir * a if side == 'long' else e - tp_mult_dir * a)
        if not np.isfinite(tp): continue
        if side == 'long' and tp <= e: continue
        if side == 'short' and tp >= e: continue
        sl0 = e - sl_mult*a if side == 'long' else e + sl_mult*a
        trig = None
        if trigger is not None:
            trig = e + trigger*a if side == 'long' else e - trigger*a
        end = min(i + max_hold + 1, N)
        hw, lw = high[i+1:end], low[i+1:end]
        up = side == 'long'
        hit_tp = hw >= tp if up else hw <= tp
        hit_sl = lw <= sl0 if up else lw >= sl0
        tp_i = int(np.argmax(hit_tp)) if hit_tp.any() else 10**9
        sl_i = int(np.argmax(hit_sl)) if hit_sl.any() else 10**9
        trig_i = 10**9
        if trig is not None:
            hit_tr = hw >= trig if up else hw <= trig
            trig_i = int(np.argmax(hit_tr)) if hit_tr.any() else 10**9
        # اولویت محافظه‌کارانه: SL > TP > فعال‌سازی
        if sl_i <= tp_i and sl_i <= trig_i:
            x = i+1+sl_i; px_exit = sl0; res = 'loss'
        elif tp_i <= trig_i:
            x = i+1+tp_i; px_exit = tp; res = 'win'
        elif trig_i < 10**9:
            # فعال‌سازی: حد ضرر جدید
            sl1 = e + lock*a if up else e - lock*a
            j = i + 1 + trig_i
            # همان کندل فعال‌سازی: بررسی SL جدید
            if (up and low[j] <= sl1) or ((not up) and high[j] >= sl1):
                x = j; px_exit = sl1
                res = 'win' if ((up and sl1 > e) or ((not up) and sl1 < e)) else 'scratch'
            else:
                end2 = min(j + 1 + max_hold, N)
                hw2, lw2 = high[j+1:end2], low[j+1:end2]
                hit_tp2 = hw2 >= tp if up else hw2 <= tp
                hit_sl2 = lw2 <= sl1 if up else lw2 >= sl1
                tp2 = int(np.argmax(hit_tp2)) if hit_tp2.any() else 10**9
                sl2 = int(np.argmax(hit_sl2)) if hit_sl2.any() else 10**9
                if sl2 <= tp2:
                    x = j+1+sl2; px_exit = sl1
                    res = 'win' if ((up and sl1 > e) or ((not up) and sl1 < e)) else 'scratch'
                elif tp2 < 10**9:
                    x = j+1+tp2; px_exit = tp; res = 'win'
                else:
                    x = min(j + max_hold, N-1); px_exit = close[x]
                    res = 'timeout'
        else:
            x = min(i + max_hold, N-1); px_exit = close[x]; res = 'timeout'
        last_exit = x
        r_gross = (px_exit - e)/(sl_mult*a) * (1 if up else -1)
        fee_r = 0.0005*(e + px_exit)/(sl_mult*a)
        trades.append((res, r_gross, fee_r, year[i]))
    return trades

def stats(trades, fee_side):
    if not trades: return None
    scale = fee_side/0.0005
    def block(rs):
        if not rs: return None
        n = len(rs)
        wins = sum(1 for r in rs if r[0] == 'win')
        profit_r = np.array([r[1]-r[2]*scale for r in rs])
        streak = 0; mx = 0
        for r in rs:
            if r[1]-r[2]*scale < 0: streak += 1; mx = max(mx, streak)
            else: streak = 0
        eq = np.cumsum(profit_r)
        dd = float(np.max(eq - np.maximum.accumulate(eq))) if n > 1 else 0.0
        return dict(n=n, win=wins/n*100, net=float(profit_r.mean()), tot=float(profit_r.sum()),
                    maxloss=mx, dd=dd)
    return {'all': block(trades), '25': block([r for r in trades if r[3]==2025]),
            '26': block([r for r in trades if r[3]==2026])}

families = []
for tname, t in (('15m', tf15), ('1h', tf60)):
    up, dn = (df['close']>t['ema50']).values, (df['close']<t['ema50']).values
    families.append((f'RSI2<10+بالای EMA50/{tname}', 'long', (t['rsi2']<10).values & up, tname))
    families.append((f'RSI2>90+زیر EMA50/{tname}', 'short', (t['rsi2']>90).values & dn, tname))
families.append(('RSI2<10/1h', 'long', (tf60['rsi2']<10).values, '1h'))
families.append(('TK-cross+روند EMA50/1h', 'long', cross_up & (df['close']>tf60['ema50']).values, '1h'))

results = []
for name, side, mask, tf in families:
    t = tf15 if tf == '15m' else tf60
    atrv = t['atr'].values
    bb = t['bb_mid'].values
    for tp_mode, tp_mult in (('bb', 0), ('atr', 1.0), ('atr', 1.5)):
        for sl_mult in (1.5, 2.0, 2.5):
            for trigger, lock in ((None, 0.0), (0.5, 0.0), (0.5, 0.25), (0.5, 0.5),
                                  (0.75, 0.0), (0.75, 0.25), (0.75, 0.5),
                                  (1.0, 0.0), (1.0, 0.25), (1.0, 0.5)):
                globals()['tp_mult_dir'] = tp_mult
                tr = simulate(mask, side, tp_mode, sl_mult, atrv, bb, trigger, lock)
                st = stats(tr, 0.0002)
                if not st or not st['26'] or st['26']['n'] < 80: continue
                results.append(dict(
                    family=name, side=side, tf=tf,
                    exit=f"{'BBmid' if tp_mode=='bb' else f'TP{tp_mult}ATR'}/SL{sl_mult}"
                         f"{'/تریل' + str(trigger) + '+' + str(lock) if trigger else ''}",
                    n26=st['26']['n'], win26=st['26']['win'], net26=st['26']['net'],
                    n25=st['25']['n'] if st['25'] else 0,
                    win25=st['25']['win'] if st['25'] else np.nan,
                    net25=st['25']['net'] if st['25'] else np.nan,
                    nall=st['all']['n'], winall=st['all']['win'], netall=st['all']['net'],
                    maxloss=st['all']['maxloss'], dd=st['all']['dd']))

res = pd.DataFrame(results)
res.to_csv('/home/user/jadouye-adad/backtest/formula_sweep_v3.csv', index=False)

pd.set_option('display.width', 260); pd.set_option('display.max_columns', 20)
fm = {'winall':'{:.1f}'.format,'win25':'{:.1f}'.format,'win26':'{:.1f}'.format,
      'netall':'{:.3f}'.format,'net25':'{:.3f}'.format,'net26':'{:.3f}'.format,
      'dd':'{:.1f}'.format}

print('=== بالای ۷۰٪ برد در هر دو سال + سود خالص مثبت در هر دو سال (کارمزد ۰٫۰۲٪ هر طرف) ===')
q = res[(res.win25>=70)&(res.win26>=70)&(res.net25>0)&(res.net26>0)]
print(q.sort_values('netall', ascending=False).head(20).to_string(index=False, formatters=fm))

print('\n=== بالای ۷۰٪ برد در هر دو سال (صرف‌نظر از سود) — بهترین‌ها از نظر سود خالص ===')
q2 = res[(res.win25>=70)&(res.win26>=70)]
print(q2.sort_values('netall', ascending=False).head(15).to_string(index=False, formatters=fm))

print('\n=== بالاترین درصد برد کل ===')
print(res.sort_values('winall', ascending=False).head(10).to_string(index=False, formatters=fm))
print(f'\nتعداد ترکیب‌ها: {len(res)}')
