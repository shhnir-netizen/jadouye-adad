# -*- coding: utf-8 -*-
"""
ربات معاملاتی خودکار «فرمول برد ۷۰٪+» — شورت RSI(2) در روند نزولی (۱ ساعته)
========================================================================
قوانین فرمول (دقیقاً منطبق بر بک‌تست تأییدشده):
  ورود شورت : RSI(2, 1h) > 90 و قیمت < EMA50(1h)
  ورود لانگ : RSI(2, 1h) < 10 و قیمت > EMA50(1h)   (اختیاری - نسخه آینه)
  حد سود   : 1.5 × ATR(14, 1h)
  حد ضرر   : 2.0 × ATR(14, 1h)
  تریل      : پس از +0.5×ATR سود، حد ضرر به (ورود ∓ 0.25×ATR) منتقل می‌شود
  خروج اجباری: پس از ۲ روز (۲۸۸۰ کندل دقیقه‌ای)

حالت‌های اجرا:
  --mode replay   اجرای موتور روی فایل CSV تاریخی و اعتبارسنجی (بدون نیاز به اینترنت)
  --mode paper    معامله‌ی کاغذی با دیتای زنده‌ی صرافی (پیش‌فرض، بدون نیاز به کلید API)
  --mode live     معامله‌ی واقعی (نیازمند کلید API صرافی)

امنیت: کلیدهای API فقط از متغیرهای محیطی خوانده می‌شوند؛ هرگز در فایل کانفیگ یا کد ننویسید.
"""
import argparse
import json
import logging
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

# ---------------------------------------------------------------- پارامترهای فرمول
RSI_LEN, EMA_LEN, ATR_LEN = 2, 50, 14
TP_MULT, SL_MULT, TRIGGER_MULT, LOCK_MULT = 1.5, 2.0, 0.5, 0.25
MAX_HOLD_1M = 2880          # ۲ روز بر حسب کندل ۱ دقیقه‌ای
MAX_HOLD_TD = timedelta(minutes=MAX_HOLD_1M)
FEE_SIDE = 0.0002           # کارمزد هر طرف برای گزارش کاغذی (۰٫۰۲٪ = میکر)

log = logging.getLogger("bot")


def setup_logging():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(levelname)-7s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[logging.StreamHandler(sys.stdout),
                  logging.FileHandler("bot.log", encoding="utf-8")],
    )


# ---------------------------------------------------------------- اندیکاتورها
def compute_rsi(s: pd.Series, n: int) -> pd.Series:
    d = s.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def compute_atr(h: pd.Series, l: pd.Series, c: pd.Series, n: int) -> pd.Series:
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def h1_indicators_from_1m(df_1m: pd.DataFrame) -> pd.DataFrame:
    """اندیکاتورهای ۱ ساعته، شیفت‌خورده روی آخرین کندل «کامل‌شده» (دقیقاً مثل بک‌تست)."""
    g = df_1m.resample("1h", label="left", closed="left")
    h1, l1, c1 = g["high"].max(), g["low"].min(), g["close"].last()
    tf = pd.DataFrame(index=c1.index)
    tf["ema50"] = c1.ewm(span=EMA_LEN, adjust=False).mean()
    tf["rsi2"] = compute_rsi(c1, RSI_LEN)
    tf["atr"] = compute_atr(h1, l1, c1, ATR_LEN)
    return tf.shift(1).reindex(df_1m.index, method="ffill")


def h1_indicators_from_h1(df_h1: pd.DataFrame) -> tuple:
    """برای حالت زنده: اندیکاتورهای آخرین کندل ۱ ساعته‌ی کامل‌شده از بافر."""
    h1, l1, c1 = df_h1["high"], df_h1["low"], df_h1["close"]
    ind = pd.DataFrame(index=df_h1.index)
    ind["ema50"] = c1.ewm(span=EMA_LEN, adjust=False).mean()
    ind["rsi2"] = compute_rsi(c1, RSI_LEN)
    ind["atr"] = compute_atr(h1, l1, c1, ATR_LEN)
    prev = ind.iloc[-2] if len(ind) >= 2 else ind.iloc[-1]
    return float(prev["rsi2"]), float(prev["ema50"]), float(prev["atr"])


# ---------------------------------------------------------------- وضعیت معامله
@dataclass
class Position:
    side: str          # 'short' | 'long'
    entry: float
    entry_ts: datetime
    entry_idx: int
    atr: float
    tp: float
    sl0: float
    trig: float
    sl1: float
    qty: float = 0.0
    activated: bool = False
    deadline_idx: int = 0
    order_ids: dict = field(default_factory=dict)


def make_position(side, idx, ts, price, atr):
    up = side == "long"
    return Position(
        side=side, entry=price, entry_ts=ts, entry_idx=idx, atr=atr,
        tp=price + TP_MULT * atr if up else price - TP_MULT * atr,
        sl0=price - SL_MULT * atr if up else price + SL_MULT * atr,
        trig=price + TRIGGER_MULT * atr if up else price - TRIGGER_MULT * atr,
        sl1=price + LOCK_MULT * atr if up else price - LOCK_MULT * atr,
        deadline_idx=idx + MAX_HOLD_1M,
    )


class PaperBroker:
    """موتور مشترک replay/paper — قوانین پر شدن دقیقاً منطبق بر بک‌تست."""

    def __init__(self, fee_side=FEE_SIDE, enable_short=True, enable_long=False):
        self.pos: Position | None = None
        self.last_exit_idx = -1
        self.fee_side = fee_side
        self.enable_short = enable_short
        self.enable_long = enable_long
        self.trades: list[dict] = []

    def on_bar(self, idx, ts, o, h, l, c, rsi2, ema50, atr) -> list:
        events = []
        if self.pos is not None:
            ev = self._manage(idx, h, l, c, ts)
            if ev:
                events.append(ev)
        if self.pos is None and idx > self.last_exit_idx:
            ev = self._maybe_enter(idx, ts, c, rsi2, ema50, atr)
            if ev:
                events.append(ev)
        return events

    def _maybe_enter(self, idx, ts, c, rsi2, ema50, atr):
        if not (np.isfinite(atr) and atr > 0):
            return None
        if not (np.isfinite(rsi2) and np.isfinite(ema50)):
            return None
        if self.enable_short and rsi2 > 90 and c < ema50:
            return self._open("short", idx, ts, c, atr)
        if self.enable_long and rsi2 < 10 and c > ema50:
            return self._open("long", idx, ts, c, atr)
        return None

    def _open(self, side, idx, ts, c, atr):
        self.pos = make_position(side, idx, ts, c, atr)
        p = self.pos
        log.info(f"ورود {side.upper()} @ {c:.2f} | TP={p.tp:.2f} | SL={p.sl0:.2f}")
        return ("enter", side, c)

    def _manage(self, idx, h, l, c, ts):
        """قوانین دقیقاً منطبق بر بک‌تست تأییدشده (formula_final.py):
        لانگ: همه‌ی برخوردها «لمس» | شورت: برخوردها «عبور کامل کندل» (کل کندل از سطح گذشته باشد)
        تنها استثنا: همان کندل فعال‌سازی تریل برای شورت «لمس» بررسی می‌شود."""
        p = self.pos
        up = p.side == "long"
        if not p.activated:
            sl_hit = (l <= p.sl0) if up else (l >= p.sl0)
            tp_hit = (h >= p.tp) if up else (h <= p.tp)
            tr_hit = (h >= p.trig) if up else (h <= p.trig)
            if sl_hit:
                return self._close(idx, ts, p.sl0, "loss")
            if tp_hit:
                return self._close(idx, ts, p.tp, "win")
            if tr_hit:
                p.activated = True
                p.deadline_idx = idx + MAX_HOLD_1M
                if (l <= p.sl1) if up else (h >= p.sl1):
                    return self._close(idx, ts, p.sl1, "win" if LOCK_MULT > 0 else "scratch")
                log.info(f"تریل فعال شد — حد ضرر جدید: {p.sl1:.2f} (حد ضرر اصلی کنار گذاشته شد)")
        else:
            # بعد از تریل — طبق بک‌تست، حد ضرر اصلی دیگر اعتبار ندارد؛ فقط sl1 و TP.
            if (l <= p.sl1) if up else (l >= p.sl1):
                return self._close(idx, ts, p.sl1, "win" if LOCK_MULT > 0 else "scratch")
            if (h >= p.tp) if up else (h <= p.tp):
                return self._close(idx, ts, p.tp, "win")
        if idx >= p.deadline_idx:
            return self._close(idx, ts, c, "timeout")
        return None

    def _close(self, idx, ts, price, res):
        p = self.pos
        r = (price - p.entry) / (SL_MULT * p.atr) * (1 if p.side == "long" else -1)
        fee_r = (p.entry + price) * self.fee_side / (SL_MULT * p.atr)
        self.trades.append(dict(t_in=p.entry_ts, t_out=ts, side=p.side, res=res,
                                entry=p.entry, exit=price, r=r, net=r - fee_r))
        log.info(f"خروج {res} @ {price:.2f} | خالص {r - fee_r:+.3f}R")
        self.pos = None
        self.last_exit_idx = idx
        return ("exit", res, price, p.side, p.qty)

    def report(self):
        if not self.trades:
            print("هیچ معامله‌ای ثبت نشد.")
            return
        n = len(self.trades)
        wins = sum(1 for t in self.trades if t["res"] == "win")
        nets = np.array([t["net"] for t in self.trades])
        print(f"\n=== گزارش {n} معامله (کارمزد {self.fee_side * 100:.3f}٪ هر طرف) ===")
        print(f"برد: {wins} ({wins / n * 100:.1f}٪) | میانگین خالص: {nets.mean():+.3f}R | مجموع: {nets.sum():+.1f}R")


# ---------------------------------------------------------------- اجرای replay روی CSV
def run_replay(csv_path: str, out_trades: str | None = None,
               enable_short: bool = True, enable_long: bool = False):
    log.info(f"بارگذاری دیتا از {csv_path} ...")
    df = pd.read_csv(csv_path, parse_dates=["timestamp"]).set_index("timestamp").sort_index()
    df = df[~df.index.duplicated(keep="first")]
    tf = h1_indicators_from_1m(df)
    broker = PaperBroker(enable_short=enable_short, enable_long=enable_long)
    o, h, l, c = (df[k].values for k in ("open", "high", "low", "close"))
    rsi2s, emas, atrs = tf["rsi2"].values, tf["ema50"].values, tf["atr"].values
    idxs = df.index
    n = len(df)
    log.info(f"{n:,} کندل ۱ دقیقه‌ای | از {idxs[0]} تا {idxs[-1]}")
    for i in range(n):
        broker.on_bar(i, idxs[i], o[i], h[i], l[i], c[i], rsi2s[i], emas[i], atrs[i])
    broker.report()
    if out_trades:
        pd.DataFrame(broker.trades).to_csv(out_trades, index=False)
        log.info(f"لیست معاملات در {out_trades} ذخیره شد.")
    return broker


# ---------------------------------------------------------------- کارگزار زنده (ccxt)
class LiveBroker:
    def __init__(self, cfg: dict):
        import ccxt
        self.cfg = cfg
        eid = cfg["exchange_id"]
        if eid not in ccxt.exchanges:
            raise SystemExit(f"صرافی '{eid}' در ccxt پشتیبانی نمی‌شود.")
        cls = getattr(ccxt, eid)
        params = {"enableRateLimit": True,
                  "options": {"defaultType": cfg.get("market_type", "swap")}}
        key = os.environ.get(cfg.get("api_key_env", "BOT_API_KEY"), "")
        sec = os.environ.get(cfg.get("api_secret_env", "BOT_API_SECRET"), "")
        pwd = os.environ.get(cfg.get("api_password_env", "BOT_API_PASSWORD"), "")
        if cfg.get("paper", True):
            self.ex = cls(params)      # کاغذی: بدون کلید، فقط دیتای عمومی
        else:
            if not key or not sec:
                raise SystemExit(
                    "کلید API پیدا نشد. متغیرهای محیطی BOT_API_KEY و BOT_API_SECRET را تنظیم کنید.\n"
                    "مثال لینوکس/مک :  export BOT_API_KEY='xxxx'\n"
                    "مثال ویندوز    :  setx BOT_API_KEY xxxx   (ترمینال جدید باز کنید)")
            params.update({"apiKey": key, "secret": sec})
            if pwd:
                params["password"] = pwd
            self.ex = cls(params)
        if cfg.get("sandbox"):
            try:
                self.ex.set_sandbox_mode(True)
                log.info("حالت سندباکس (تست‌نت صرافی — پول مجازی) فعال شد.")
            except Exception as e:
                log.warning(f"این صرافی سندباکس ندارد: {e}")
        self.symbol = cfg["symbol"]
        self.paper = cfg.get("paper", True)
        self.paper_balance = float(cfg.get("virtual_balance_usdt", 1000))
        self.risk_pct = float(cfg.get("risk_pct", 1.0)) / 100.0
        self.leverage = int(cfg.get("leverage", 1))
        self.soft_stop = False         # اگر صرافی سفارش استاپ نپذیرد True می‌شود
        self.state_file = Path(cfg.get("state_file", "bot_state.json"))
        self.last_bar_ts = None
        self._load_state()

    def _load_state(self):
        if self.state_file.exists():
            st = json.loads(self.state_file.read_text(encoding="utf-8"))
            self.last_bar_ts = st.get("last_bar_ts")
            self.paper_balance = st.get("paper_balance", self.paper_balance)
            log.info("وضعیت قبلی بات بارگذاری شد.")

    def _save_state(self):
        self.state_file.write_text(json.dumps({
            "last_bar_ts": self.last_bar_ts,
            "paper_balance": self.paper_balance,
        }, ensure_ascii=False), encoding="utf-8")

    # --- دیتا ---
    def fetch_1m(self, limit=5):
        return self.ex.fetch_ohlcv(self.symbol, "1m", limit=limit)

    def fetch_h1_frame(self, limit=500) -> pd.DataFrame:
        rows = self.ex.fetch_ohlcv(self.symbol, "1h", limit=limit)
        df = pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume"])
        df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
        return df.set_index("timestamp")

    def last_price(self) -> float:
        return float(self.ex.fetch_ticker(self.symbol)["last"])

    def balance_usdt(self) -> float:
        if self.paper:
            return self.paper_balance
        bal = self.ex.fetch_balance()
        for coin in ("USDT", "USDC", "USD"):
            if coin in bal and bal[coin].get("free") is not None:
                return float(bal[coin]["free"])
        raise RuntimeError("موجودی USDT پیدا نشد.")

    def position_amount(self) -> float:
        """مقدار باز موقعیت (در بازار فیوچرز). برای اسپات صفر برمی‌گرداند."""
        if self.paper:
            return 0.0
        try:
            for p in self.ex.fetch_positions([self.symbol]):
                if p.get("symbol") == self.symbol:
                    return abs(float(p.get("contracts") or 0))
        except Exception:
            pass
        return 0.0

    # --- اندازه‌ی پوزیشن ---
    def position_size(self, price: float, atr: float) -> float:
        sl_dist = SL_MULT * atr
        risk_usdt = self.balance_usdt() * self.risk_pct
        qty = min(risk_usdt / sl_dist, self.balance_usdt() * max(self.leverage, 1) / price)
        try:
            qty = float(self.ex.amount_to_precision(self.symbol, qty))
        except Exception:
            qty = round(qty, 6)
        return qty

    # --- سفارش‌ها ---
    def enter(self, side: str, price: float, atr: float) -> float:
        qty = self.position_size(price, atr)
        if qty <= 0:
            log.warning("حجم محاسبه‌شده صفر است — معامله لغو شد.")
            return 0.0
        if self.paper:
            log.info(f"[کاغذی] ورود {side} | حجم {qty}")
            return qty
        o_side = "sell" if side == "short" else "buy"
        if self.leverage > 1:
            try:
                self.ex.set_leverage(self.leverage, self.symbol)
            except Exception as e:
                log.warning(f"تنظیم اهرم انجام نشد: {e}")
        try:
            if self.cfg.get("entry_order", "market") == "limit":
                o = self.ex.create_order(self.symbol, "limit", o_side, qty, price,
                                         params={"reduceOnly": False})
            else:
                o = self.ex.create_order(self.symbol, "market", o_side, qty, None,
                                         params={"reduceOnly": False})
            log.info(f"سفارش ورود ثبت شد: id={o.get('id')} | حجم {qty}")
            return qty
        except Exception as e:
            log.error(f"سفارش ورود ناموفق: {e}")
            return 0.0

    def place_exit_order(self, side: str, qty: float, price: float, stop: bool):
        """سفارش خروج: limit برای حد سود، stop_market برای حد ضرر."""
        if self.paper:
            return None
        o_side = "buy" if side == "short" else "sell"
        attempts = ([("stop_market", None, {"stopPrice": price, "reduceOnly": True}),
                     ("stop", price, {"stopPrice": price, "reduceOnly": True})]
                    if stop else
                    [("limit", price, {"reduceOnly": True})])
        for otype, oprice, params in attempts:
            try:
                o = self.ex.create_order(self.symbol, otype, o_side, qty, oprice, params=params)
                log.info(f"سفارش خروج ({otype}) ثبت شد @ {price:.2f} | id={o.get('id')}")
                return o.get("id")
            except Exception as e:
                log.warning(f"سفارش {otype} ناموفق: {e}")
        if stop:
            self.soft_stop = True
            log.warning("سفارش استاپ پشتیبانی نمی‌شود — «استاپ نرم» فعال شد (پایش قیمت توسط خود بات).")
        return None

    def cancel_order(self, order_id):
        if self.paper or not order_id:
            return
        try:
            self.ex.cancel_order(order_id, self.symbol)
        except Exception as e:
            log.warning(f"لغو سفارش {order_id} ناموفق: {e}")

    def close_position_market(self, side: str, qty: float):
        if self.paper:
            log.info(f"[کاغذی] بستن موقعیت {side}")
            return
        o_side = "buy" if side == "short" else "sell"
        try:
            self.ex.create_order(self.symbol, "market", o_side, qty, None, params={"reduceOnly": True})
            log.info("موقعیت با مارکت بسته شد.")
        except Exception as e:
            log.error(f"بستن موقعیت ناموفق: {e}")


# ---------------------------------------------------------------- حلقه‌ی اصلی زنده/کاغذی
def run_live(cfg: dict, once: bool = False):
    """موتور (PaperBroker) مغز تصمیم‌گیری است — دقیقاً قوانین بک‌تست تأییدشده.
    کارگزار (LiveBroker) دست‌های اجراست: ثبت سفارش و بستن موقعیت.
    once=True: همه‌ی کندل‌های جامانده را پردازش کن و خارج شو (برای اجرای دوره‌ای مثل GitHub Actions)."""
    broker = LiveBroker(cfg)
    enable_short = cfg.get("enable_short", True)
    enable_long = cfg.get("enable_long", False)
    poll = int(cfg.get("poll_seconds", 30))
    disaster_buf = float(cfg.get("disaster_buffer_atr", 1.0))
    log.info(f"شروع به کار روی {broker.symbol} | صرافی: {cfg['exchange_id']} | حالت: "
             + ("کاغذی (paper)" if broker.paper else "⚡ زنده (live)"))

    engine = PaperBroker(enable_short=enable_short, enable_long=enable_long)
    try:
        rsi2, ema50, atr = h1_indicators_from_h1(broker.fetch_h1_frame(limit=500))
    except Exception as e:
        raise SystemExit(
            f"\nخطا در دریافت دیتا از صرافی: {e}\n"
            "احتمالاً نماد (symbol) در config.json با این صرافی سازگار نیست.\n"
            "برای تست کاغذی، در config.json این دو خط را تنظیم کنید:\n"
            '  "symbol": "BTC/USDT",\n'
            '  "market_type": "spot",\n'
            "(دیتای اسپات برای محاسبه‌ی سیگنال‌ها کافی است)\n")
    log.info(f"اندیکاتورها (آخرین ساعت کامل): RSI2={rsi2:.1f} | EMA50={ema50:.2f} | ATR={atr:.2f}")
    last_refresh = time.time()
    bar_idx = 0

    while True:
        try:
            if time.time() - last_refresh > 300:
                rsi2, ema50, atr = h1_indicators_from_h1(broker.fetch_h1_frame(limit=500))
                last_refresh = time.time()
                log.info(f"به‌روزرسانی: RSI2={rsi2:.1f} | EMA50={ema50:.2f} | ATR={atr:.2f}")

            for row in broker.fetch_1m(limit=100)[:-1]:    # کندل‌های بسته‌شده (با پوشش وقفه‌ها)
                ts = datetime.fromtimestamp(row[0] / 1000, tz=timezone.utc)
                ts_s = ts.isoformat()
                if broker.last_bar_ts and ts_s <= broker.last_bar_ts:
                    continue
                bar_idx += 1
                prev_pos = engine.pos
                events = engine.on_bar(bar_idx, ts, row[1], row[2], row[3], row[4],
                                       rsi2, ema50, atr)
                for ev in events:
                    if ev[0] == "enter":
                        side, price = ev[1], ev[2]
                        qty = broker.enter(side, price, atr)
                        if qty > 0 and engine.pos is not None:
                            engine.pos.qty = qty
                            engine.pos.order_ids["tp"] = broker.place_exit_order(
                                side, qty, engine.pos.tp, stop=False)
                            # استاپ فاجعه: فقط محافظت سرمایه در قطعی بات — خارج از قوانین فرمول
                            d = (engine.pos.sl0 + disaster_buf * atr if side == "short"
                                 else engine.pos.sl0 - disaster_buf * atr)
                            engine.pos.order_ids["disaster"] = broker.place_exit_order(
                                side, qty, d, stop=True)
                        elif engine.pos is not None:
                            log.warning("ورود انجام نشد — موقعیت مجازی لغو شد.")
                            engine.pos = None
                    elif ev[0] == "exit":
                        _, res, price, side, qty = ev
                        log.info(f"خروج {res} @ {price:.2f}")
                        if prev_pos is not None:
                            r = ((price - prev_pos.entry) / (SL_MULT * prev_pos.atr)
                                 * (1 if side == "long" else -1))
                            fee_r = (prev_pos.entry + price) * FEE_SIDE / (SL_MULT * prev_pos.atr)
                            rec = dict(t_in=str(prev_pos.entry_ts), t_out=str(ts),
                                       side=side, res=res, entry=prev_pos.entry,
                                       exit=price, r=r, net=r - fee_r)
                            with open("paper_trades.jsonl", "a", encoding="utf-8") as f:
                                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                        if not broker.paper and prev_pos is not None:
                            broker.cancel_order(prev_pos.order_ids.get("tp"))
                            broker.cancel_order(prev_pos.order_ids.get("disaster"))
                            if broker.position_amount() > 0:
                                broker.close_position_market(side, qty)
                broker.last_bar_ts = ts_s
                broker._save_state()

            if once:
                log.info("اجرای یک‌باره تمام شد.")
                break
            time.sleep(poll)
        except KeyboardInterrupt:
            log.info("توقف توسط کاربر.")
            break
        except Exception as e:
            if once:
                raise
            log.error(f"خطا در حلقه: {e} — تلاش مجدد تا ۶۰ ثانیه دیگر")
            time.sleep(60)


# ---------------------------------------------------------------- نقطه‌ی شروع
def load_config(path: str) -> dict:
    p = Path(path)
    if not p.exists():
        raise SystemExit(f"فایل کانفیگ پیدا نشد: {path}\nابتدا config.example.json را به config.json کپی و ویرایش کنید.")
    return json.loads(p.read_text(encoding="utf-8"))


def main():
    setup_logging()
    ap = argparse.ArgumentParser(description="ربات فرمول برد ۷۰٪+")
    ap.add_argument("--mode", choices=["replay", "paper", "live"], default="replay")
    ap.add_argument("--data", default="", help="فایل CSV کندل‌های ۱ دقیقه‌ای (برای replay)")
    ap.add_argument("--config", default="config.json", help="فایل کانفیگ (برای paper/live)")
    ap.add_argument("--out", default="replay_trades.csv", help="خروجی معاملات replay")
    ap.add_argument("--long", action="store_true", help="فعال‌سازی نسخه‌ی آینه‌ی لانگ در replay")
    ap.add_argument("--once", action="store_true", help="یک اجرا و خروج (برای GitHub Actions / cron)")
    args = ap.parse_args()

    if args.mode == "replay":
        if not args.data or not Path(args.data).exists():
            raise SystemExit("فایل دیتا را با --data مشخص کنید (مثال: --data BTC_1m.csv)")
        run_replay(args.data, args.out, enable_long=args.long)
    else:
        cfg = load_config(args.config)
        cfg["paper"] = (args.mode == "paper")
        run_live(cfg, once=args.once)


if __name__ == "__main__":
    main()
