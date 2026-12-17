"""SQLite WAL state store for multi-symbol positions, trailing extremes & audit logs."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from models import ClosedDeal, StrategySignal


class StateStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(db_path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.execute("PRAGMA synchronous=NORMAL;")
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS kv (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS active_positions (
                ticket INTEGER PRIMARY KEY,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                volume REAL NOT NULL,
                open_price REAL NOT NULL,
                sl REAL NOT NULL,
                tp REAL NOT NULL,
                highest_price REAL NOT NULL,
                lowest_price REAL NOT NULL,
                open_time_utc TEXT NOT NULL,
                last_trail_bar_utc TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS closed_trades (
                position_ticket INTEGER PRIMARY KEY,
                deal_ticket INTEGER NOT NULL,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                volume REAL NOT NULL,
                open_price REAL NOT NULL,
                close_price REAL NOT NULL,
                open_time_utc TEXT NOT NULL,
                close_time_utc TEXT NOT NULL,
                profit_gross REAL NOT NULL,
                commission REAL NOT NULL,
                swap REAL NOT NULL,
                profit_net REAL NOT NULL,
                exit_reason TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS signals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                bar_time_utc TEXT NOT NULL,
                allowed INTEGER NOT NULL,
                side TEXT,
                reasons_json TEXT NOT NULL,
                metrics_json TEXT NOT NULL,
                note TEXT
            );
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts_utc TEXT NOT NULL,
                event_type TEXT NOT NULL,
                payload_json TEXT NOT NULL
            );
            """
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def get_kv(self, key: str) -> Optional[str]:
        row = self.conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return str(row["value"]) if row else None

    def set_kv(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO kv(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        self.conn.commit()

    def get_last_bar(self, symbol: str, timeframe: str) -> Optional[datetime]:
        raw = self.get_kv(f"last_bar:{timeframe}:{symbol}")
        return datetime.fromisoformat(raw) if raw else None

    def set_last_bar(self, symbol: str, timeframe: str, bar_ts: datetime) -> None:
        self.set_kv(f"last_bar:{timeframe}:{symbol}", bar_ts.astimezone(timezone.utc).isoformat())

    def get_or_create_period_equity(self, period_key: str, equity: float) -> float:
        raw = self.get_kv(f"eq:{period_key}")
        if raw is not None:
            return float(raw)
        self.set_kv(f"eq:{period_key}", f"{equity:.2f}")
        return equity

    def get_consecutive_losses(self) -> int:
        return int(self.get_kv("consecutive_losses") or "0")

    def set_consecutive_losses(self, count: int) -> None:
        self.set_kv("consecutive_losses", str(count))

    def get_cooldown_until(self) -> Optional[datetime]:
        raw = self.get_kv("cooldown_until")
        return datetime.fromisoformat(raw) if raw else None

    def set_cooldown_until(self, dt: Optional[datetime]) -> None:
        if dt is None:
            self.conn.execute("DELETE FROM kv WHERE key='cooldown_until'")
            self.conn.commit()
        else:
            self.set_kv("cooldown_until", dt.astimezone(timezone.utc).isoformat())

    def register_active_position(
        self,
        ticket: int,
        symbol: str,
        side: str,
        volume: float,
        open_price: float,
        sl: float,
        tp: float,
        open_time_utc: datetime,
        open_bar_utc: datetime,
    ) -> None:
        self.conn.execute(
            """
            INSERT OR REPLACE INTO active_positions
            (ticket, symbol, side, volume, open_price, sl, tp, highest_price, lowest_price, open_time_utc, last_trail_bar_utc)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ticket,
                symbol,
                side,
                volume,
                open_price,
                sl,
                tp,
                open_price,
                open_price,
                open_time_utc.astimezone(timezone.utc).isoformat(),
                open_bar_utc.astimezone(timezone.utc).isoformat(),
            ),
        )
        self.conn.commit()

    def get_active_position(self, ticket: int) -> Optional[Dict[str, Any]]:
        row = self.conn.execute("SELECT * FROM active_positions WHERE ticket=?", (ticket,)).fetchone()
        return dict(row) if row else None

    def all_active_positions(self) -> List[Dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM active_positions").fetchall()
        return [dict(r) for r in rows]

    def update_extremes_and_sl(
        self, ticket: int, highest: float, lowest: float, sl: float, bar_utc: datetime
    ) -> None:
        self.conn.execute(
            """
            UPDATE active_positions
            SET highest_price=?, lowest_price=?, sl=?, last_trail_bar_utc=?
            WHERE ticket=?
            """,
            (highest, lowest, sl, bar_utc.astimezone(timezone.utc).isoformat(), ticket),
        )
        self.conn.commit()

    def remove_active_position(self, ticket: int) -> None:
        self.conn.execute("DELETE FROM active_positions WHERE ticket=?", (ticket,))
        self.conn.commit()

    def record_closed_deal(self, deal: ClosedDeal) -> None:
        self.conn.execute(
            """
            INSERT OR IGNORE INTO closed_trades
            (position_ticket, deal_ticket, symbol, side, volume, open_price, close_price,
             open_time_utc, close_time_utc, profit_gross, commission, swap, profit_net, exit_reason)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                deal.position_ticket,
                deal.ticket,
                deal.symbol,
                deal.side.value,
                deal.volume,
                deal.open_price,
                deal.close_price,
                deal.open_time.astimezone(timezone.utc).isoformat(),
                deal.close_time.astimezone(timezone.utc).isoformat(),
                deal.profit_gross,
                deal.commission,
                deal.swap,
                deal.profit_net,
                deal.exit_reason,
            ),
        )
        self.conn.commit()

    def trades_and_pnl_since(self, since_utc: datetime) -> Tuple[int, float]:
        iso = since_utc.astimezone(timezone.utc).isoformat()
        row = self.conn.execute(
            "SELECT COUNT(*) AS cnt, COALESCE(SUM(profit_net), 0.0) AS pnl FROM closed_trades WHERE close_time_utc >= ?",
            (iso,),
        ).fetchone()
        return int(row["cnt"]), float(row["pnl"])

    def log_signal(self, sig: StrategySignal) -> None:
        self.conn.execute(
            "INSERT INTO signals(symbol, bar_time_utc, allowed, side, reasons_json, metrics_json, note) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                sig.symbol,
                sig.bar_time.astimezone(timezone.utc).isoformat(),
                1 if sig.allowed else 0,
                sig.side.value if sig.side else None,
                json.dumps(sig.reasons),
                json.dumps(sig.metrics),
                sig.note,
            ),
        )
        self.conn.commit()

    def log_event(self, event_type: str, payload: Dict[str, Any], now_utc: Optional[datetime] = None) -> None:
        ts = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
        self.conn.execute(
            "INSERT INTO events(ts_utc, event_type, payload_json) VALUES (?, ?, ?)",
            (ts, event_type, json.dumps(payload)),
        )
        self.conn.commit()

    def summary_stats(self) -> Dict[str, Any]:
        row = self.conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(profit_net), 0.0) AS net FROM closed_trades"
        ).fetchone()
        wins = self.conn.execute("SELECT COUNT(*) AS w FROM closed_trades WHERE profit_net > 0").fetchone()
        active = self.conn.execute("SELECT COUNT(*) AS a FROM active_positions").fetchone()
        n = int(row["n"])
        return {
            "total_trades": n,
            "wins": int(wins["w"]),
            "win_rate_pct": round((int(wins["w"]) / n) * 100.0, 2) if n else 0.0,
            "net_pnl": round(float(row["net"]), 2),
            "active_positions": int(active["a"]),
            "consecutive_losses": self.get_consecutive_losses(),
            "cooldown_until": self.get_kv("cooldown_until"),
        }

    def recent_closed_trades(self, limit: int = 10) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM closed_trades ORDER BY close_time_utc DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]
