"""Economic calendar & central bank blackout filter (EUR/GBP focused)."""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional, Tuple


@dataclass(frozen=True)
class CalendarEvent:
    name: str
    currency: str  # EUR, GBP, USD, ALL
    impact: str  # HIGH, MEDIUM, LOW
    event_time_utc: Optional[datetime] = None
    full_day_date: Optional[date] = None
    full_day_blackout: bool = False


class NewsFilter:
    """Blocks trading around High-Impact EUR/GBP news & full-day ECB/BoE meetings."""

    def __init__(
        self,
        events: List[CalendarEvent],
        blackout_minutes: int = 60,
        relevant_currencies: Tuple[str, ...] = ("EUR", "GBP"),
        fail_closed_if_stale: bool = False,
        last_covered_date: Optional[date] = None,
    ) -> None:
        self.events = events
        self.blackout_minutes = blackout_minutes
        self.relevant_currencies = tuple(c.upper() for c in relevant_currencies)
        self.fail_closed_if_stale = fail_closed_if_stale
        self.last_covered_date = last_covered_date

    @classmethod
    def from_json(
        cls,
        path: Path,
        blackout_minutes: int = 60,
        relevant_currencies: Tuple[str, ...] = ("EUR", "GBP"),
        fail_closed_if_stale: bool = False,
    ) -> "NewsFilter":
        if not path.exists():
            return cls(
                events=[],
                blackout_minutes=blackout_minutes,
                relevant_currencies=relevant_currencies,
                fail_closed_if_stale=fail_closed_if_stale,
                last_covered_date=None,
            )
        raw = json.loads(path.read_text(encoding="utf-8"))
        events: List[CalendarEvent] = []
        covered_raw = raw.get("coverage_end_date")
        covered = date.fromisoformat(covered_raw) if covered_raw else None

        for item in raw.get("events", []):
            cur = str(item.get("currency", "")).upper()
            impact = str(item.get("impact", "HIGH")).upper()
            name = str(item.get("name", "event"))
            full_day = bool(item.get("full_day_blackout", False))
            if full_day and item.get("date"):
                events.append(
                    CalendarEvent(
                        name=name,
                        currency=cur,
                        impact=impact,
                        full_day_date=date.fromisoformat(item["date"]),
                        full_day_blackout=True,
                    )
                )
            elif item.get("timestamp_utc"):
                ts = _parse_utc(item["timestamp_utc"])
                events.append(
                    CalendarEvent(
                        name=name,
                        currency=cur,
                        impact=impact,
                        event_time_utc=ts,
                        full_day_blackout=False,
                    )
                )

        if covered is None and events:
            dates = [
                e.full_day_date if e.full_day_date else e.event_time_utc.date()
                for e in events
                if e.full_day_date or e.event_time_utc
            ]
            if dates:
                covered = max(dates)

        return cls(
            events=events,
            blackout_minutes=blackout_minutes,
            relevant_currencies=relevant_currencies,
            fail_closed_if_stale=fail_closed_if_stale,
            last_covered_date=covered,
        )

    def is_stale(self, now_utc: datetime) -> bool:
        if self.last_covered_date is None:
            return True
        return now_utc.astimezone(timezone.utc).date() > self.last_covered_date

    def is_blocked(self, when_utc: datetime) -> Tuple[bool, str]:
        ts = when_utc.astimezone(timezone.utc)
        if self.fail_closed_if_stale and self.is_stale(ts):
            return True, f"news_calendar_stale(covered_until={self.last_covered_date})"

        window = timedelta(minutes=self.blackout_minutes)
        today = ts.date()

        for ev in self.events:
            if ev.impact != "HIGH":
                continue
            if ev.currency not in self.relevant_currencies and ev.currency != "ALL":
                continue
            if ev.full_day_blackout and ev.full_day_date == today:
                return True, f"central_bank_full_day_blackout({ev.currency}:{ev.name})"
            if ev.event_time_utc is not None and abs(ts - ev.event_time_utc) <= window:
                return True, f"high_impact_news_blackout({ev.currency}:{ev.name})"

        return False, ""


def _parse_utc(value: str) -> datetime:
    cleaned = value.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def import_events_from_csv(csv_path: Path, json_out_path: Path) -> int:
    """Import High-Impact events from CSV into economic_calendar.json (preserving existing).

    Expected CSV headers: timestamp_utc (or date), currency, impact, name, full_day_blackout
    """
    existing = {"description": "EUR/GBP economic calendar", "events": []}
    if json_out_path.exists():
        existing = json.loads(json_out_path.read_text(encoding="utf-8"))

    events = list(existing.get("events", []))
    seen = {
        (e.get("date", ""), e.get("timestamp_utc", ""), e.get("currency", ""), e.get("name", ""))
        for e in events
    }

    added = 0
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            cur = (row.get("currency") or "").strip().upper()
            impact = (row.get("impact") or "HIGH").strip().upper()
            name = (row.get("name") or "").strip()
            full_day = (row.get("full_day_blackout") or "").strip().lower() in ("1", "true", "yes")
            d_val = (row.get("date") or "").strip()
            ts_val = (row.get("timestamp_utc") or "").strip()
            if not cur or not name or (not d_val and not ts_val):
                continue
            key = (d_val, ts_val, cur, name)
            if key in seen:
                continue
            seen.add(key)
            entry = {"currency": cur, "impact": impact, "name": name, "full_day_blackout": full_day}
            if full_day and d_val:
                entry["date"] = date.fromisoformat(d_val).isoformat()
            elif ts_val:
                entry["timestamp_utc"] = _parse_utc(ts_val).strftime("%Y-%m-%dT%H:%M:%SZ")
            else:
                continue
            events.append(entry)
            added += 1

    existing["events"] = events
    all_dates = []
    for e in events:
        if e.get("date"):
            all_dates.append(e["date"])
        elif e.get("timestamp_utc"):
            all_dates.append(e["timestamp_utc"][:10])
    if all_dates:
        existing["coverage_end_date"] = max(all_dates)

    json_out_path.parent.mkdir(parents=True, exist_ok=True)
    json_out_path.write_text(json.dumps(existing, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return added
