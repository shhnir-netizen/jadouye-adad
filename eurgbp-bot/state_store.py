"""Durable SQLite (WAL) state store for positions, circuit breakers, and audit trails."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from models import ClosedDeal, StrategySignal


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _parse_iso(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class StateStore:
    """Thread-safe/restart-safe SQLite store preventing duplicate trades & state loss."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.execute("PRAGMA synchronous=FULL;")
        self._init_schema()

    def close(self) -> None:
        self.conn.close()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS kv_state (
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
                open_time_utc TEXT NOT NULL,
                open_bar_utc TEXT NOT NULL,
                max_bars_held INTEGER NOT NULL,
                bars_held INTEGER NOT NULL DEFAULT 0,
                last_counted_bar_utc TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS closed_trades (
                position_ticket INTEGER PRIMARY KEY,
                deal_ticket INTEGER,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                volume REAL NOT NULL,
                open_price REAL NOT NULL,
                close_price REAL NOT NULL,
                sl REAL NOT NULL,
                tp REAL NOT NULL,
                open_time_utc TEXT NOT NULL,
                close_time_utc TEXT NOT NULL,
                profit_gross REAL NOT NULL,
                commission REAL NOT NULL,
                swap REAL NOT NULL,
                profit_net REAL NOT NULL,
                exit_reason TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS equity_anchors (
                period_key TEXT PRIMARY KEY,
                start_equity REAL NOT NULL,
                recorded_at_utc TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS audit_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at_utc TEXT NOT NULL,
                event_type TEXT NOT NULL,
                payload_json TEXT NOT NULL
            );
            """
        )
        self.conn.commit()

    def get_kv(self, key: str, default: Optional[str] = None) -> Optional[str]:
        row = self.conn.execute("SELECT value FROM kv_state WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def set_kv(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO kv_state(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        self.conn.commit()

    def get_last_evaluated_bar(self, timeframe: str = "M15") -> Optional[datetime]:
        key = "last_evaluated_m15_bar" if timeframe == "M15" else f"last_evaluated_{timeframe.lower()}_bar"
        return _parse_iso(self.get_kv(key))

    def set_last_evaluated_bar(self, bar_time: datetime, timeframe: str = "M15") -> None:
        key = "last_evaluated_m15_bar" if timeframe == "M15" else f"last_evaluated_{timeframe.lower()}_bar"
        self.set_kv(key, _iso(bar_time))

    def get_consecutive_losses(self) -> int:
        return int(self.get_kv("consecutive_losses", "0") or "0")

    def set_consecutive_losses(self, count: int) -> None:
        self.set_kv("consecutive_losses", str(max(0, count)))

    def get_cooldown_until(self) -> Optional[datetime]:
        return _parse_iso(self.get_kv("cooldown_until_utc"))

    def set_cooldown_until(self, dt: Optional[datetime]) -> None:
        if dt is None:
            self.conn.execute("DELETE FROM kv_state WHERE key = 'cooldown_until_utc'")
            self.conn.commit()
        else:
            self.set_kv("cooldown_until_utc", _iso(dt))

    def get_or_create_period_equity(self, period_key: str, current_equity: float, now_utc: datetime) -> float:
        row = self.conn.execute(
            "SELECT start_equity FROM equity_anchors WHERE period_key = ?", (period_key,)
        ).fetchone()
        if row:
            return float(row["start_equity"])
        self.conn.execute(
            "INSERT INTO equity_anchors(period_key, start_equity, recorded_at_utc) VALUES (?, ?, ?)",
            (period_key, float(current_equity), _iso(now_utc)),
        )
        self.conn.commit()
        return float(current_equity)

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
        max_bars_held: int,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO active_positions(
                ticket, symbol, side, volume, open_price, sl, tp,
                open_time_utc, open_bar_utc, max_bars_held, bars_held, last_counted_bar_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
            ON CONFLICT(ticket) DO UPDATE SET
                volume = excluded.volume,
                sl = excluded.sl,
                tp = excluded.tp
            """,
            (
                ticket,
                symbol,
                side,
                volume,
                open_price,
                sl,
                tp,
                _iso(open_time_utc),
                _iso(open_bar_utc),
                max_bars_held,
                _iso(open_bar_utc),
            ),
        )
        self.conn.commit()

    def get_active_position(self, ticket: int) -> Optional[Dict[str, Any]]:
        row = self.conn.execute(
            "SELECT * FROM active_positions WHERE ticket = ?", (ticket,)
        ).fetchone()
        return dict(row) if row else None

    def list_active_positions(self) -> List[Dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM active_positions ORDER BY ticket").fetchall()
        return [dict(r) for r in rows]

    def increment_bars_held(self, ticket: int, closed_bar_utc: datetime) -> int:
        row = self.get_active_position(ticket)
        if not row:
            return 0
        last_counted = _parse_iso(row["last_counted_bar_utc"])
        if last_counted is not None and closed_bar_utc.astimezone(timezone.utc) <= last_counted:
            return int(row["bars_held"])
        new_count = int(row["bars_held"]) + 1
        self.conn.execute(
            "UPDATE active_positions SET bars_held = ?, last_counted_bar_utc = ? WHERE ticket = ?",
            (new_count, _iso(closed_bar_utc), ticket),
        )
        self.conn.commit()
        return new_count

    def remove_active_position(self, ticket: int) -> None:
        self.conn.execute("DELETE FROM active_positions WHERE ticket = ?", (ticket,))
        self.conn.commit()

    def record_closed_deal(self, deal: ClosedDeal) -> bool:
        """Persist closed trade idempotently. Returns True if newly inserted."""
        cur = self.conn.execute(
            """
            INSERT OR IGNORE INTO closed_trades(
                position_ticket, deal_ticket, symbol, side, volume,
                open_price, close_price, sl, tp,
                open_time_utc, close_time_utc,
                profit_gross, commission, swap, profit_net, exit_reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                deal.position_ticket,
                deal.ticket,
                deal.symbol,
                deal.side.value,
                deal.volume,
                deal.open_price,
                deal.close_price,
                deal.sl,
                deal.tp,
                _iso(deal.open_time),
                _iso(deal.close_time),
                deal.profit_gross,
                deal.commission,
                deal.swap,
                deal.profit_net,
                deal.exit_reason,
            ),
        )
        self.conn.commit()
        return cur.rowcount > 0

    def trades_and_pnl_since(self, start_utc: datetime) -> Tuple[int, float]:
        row = self.conn.execute(
            "SELECT COUNT(*) AS cnt, COALESCE(SUM(profit_net), 0.0) AS pnl "
            "FROM closed_trades WHERE open_time_utc >= ?",
            (_iso(start_utc),),
        ).fetchone()
        return int(row["cnt"]), float(row["pnl"])

    def pnl_closed_since(self, start_utc: datetime) -> float:
        row = self.conn.execute(
            "SELECT COALESCE(SUM(profit_net), 0.0) AS pnl "
            "FROM closed_trades WHERE close_time_utc >= ?",
            (_iso(start_utc),),
        ).fetchone()
        return float(row["pnl"])

    def recent_closed_trades(self, limit: int = 20) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM closed_trades ORDER BY close_time_utc DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def summary_stats(self) -> Dict[str, Any]:
        row = self.conn.execute(
            """
            SELECT
                COUNT(*) AS total_trades,
                COALESCE(SUM(CASE WHEN profit_net > 0 THEN 1 ELSE 0 END), 0) AS wins,
                COALESCE(SUM(CASE WHEN profit_net <= 0 THEN 1 ELSE 0 END), 0) AS losses,
                COALESCE(SUM(profit_net), 0.0) AS net_pnl
            FROM closed_trades
            """
        ).fetchone()
        total = int(row["total_trades"])
        wins = int(row["wins"])
        return {
            "total_trades": total,
            "wins": wins,
            "losses": int(row["losses"]),
            "win_rate_pct": round((wins / total) * 100.0, 2) if total > 0 else 0.0,
            "net_pnl": round(float(row["net_pnl"]), 2),
            "consecutive_losses": self.get_consecutive_losses(),
            "cooldown_until_utc": self.get_kv("cooldown_until_utc"),
            "last_evaluated_m15_bar": self.get_kv("last_evaluated_m15_bar"),
            "last_evaluated_h1_bar": self.get_kv("last_evaluated_h1_bar"),
            "open_positions": len(self.list_active_positions()),
        }

    def log_event(self, event_type: str, payload: Dict[str, Any], now_utc: Optional[datetime] = None) -> None:
        ts = _iso(now_utc or datetime.now(timezone.utc))
        self.conn.execute(
            "INSERT INTO audit_events(created_at_utc, event_type, payload_json) VALUES (?, ?, ?)",
            (ts, event_type, json.dumps(payload, ensure_ascii=False, default=str)),
        )
        self.conn.commit()

    def log_signal(self, signal: StrategySignal) -> None:
        self.log_event(
            "signal_evaluated",
            {
                "bar_time": _iso(signal.bar_time),
                "allowed": signal.allowed,
                "side": signal.side.value if signal.side else None,
                "score_buy": signal.score_buy,
                "score_sell": signal.score_sell,
                "kill_switch_reasons": signal.kill_switch_reasons,
                "tp_pips": signal.tp_pips,
                "sl_pips": signal.sl_pips,
                "metrics": signal.metrics,
                "note": signal.note,
            },
        )
