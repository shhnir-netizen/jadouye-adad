"""Unit tests for the economic calendar & central bank blackout filter."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from news_filter import CalendarEvent, NewsFilter, import_events_from_csv


class TestNewsFilter(unittest.TestCase):
    def test_verified_calendar_blocks_dec_17_2026(self) -> None:
        cal_path = Path(__file__).resolve().parent.parent / "data" / "economic_calendar.json"
        nf = NewsFilter.from_json(cal_path, blackout_minutes=60)
        blocked, reason = nf.is_blocked(datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc))
        self.assertTrue(blocked)
        self.assertIn("central_bank_full_day_blackout", reason)

        ok_blocked, _ = nf.is_blocked(datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc))
        self.assertFalse(ok_blocked)
        self.assertFalse(nf.is_stale(datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc)))
        self.assertTrue(nf.is_stale(datetime(2028, 1, 1, 0, 0, tzinfo=timezone.utc)))

    def test_window_and_currency_filtering(self) -> None:
        ev_time = datetime(2026, 12, 16, 13, 30, tzinfo=timezone.utc)
        nf = NewsFilter(
            events=[
                CalendarEvent("UK CPI", "GBP", "HIGH", event_time_utc=ev_time),
                CalendarEvent("AUD Jobs", "AUD", "HIGH", event_time_utc=ev_time),
                CalendarEvent("EUR Speech", "EUR", "LOW", event_time_utc=ev_time),
            ],
            blackout_minutes=60,
        )
        self.assertTrue(nf.is_blocked(datetime(2026, 12, 16, 12, 30, tzinfo=timezone.utc))[0])
        self.assertTrue(nf.is_blocked(datetime(2026, 12, 16, 14, 30, tzinfo=timezone.utc))[0])
        self.assertFalse(nf.is_blocked(datetime(2026, 12, 16, 14, 31, tzinfo=timezone.utc))[0])

    def test_fail_closed_when_stale(self) -> None:
        nf = NewsFilter(events=[], fail_closed_if_stale=True, last_covered_date=None)
        blocked, reason = nf.is_blocked(datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc))
        self.assertTrue(blocked)
        self.assertIn("stale", reason)

    def test_csv_import_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            csv_p = Path(tmp) / "events.csv"
            json_p = Path(tmp) / "cal.json"
            csv_p.write_text(
                "timestamp_utc,date,currency,impact,name,full_day_blackout\n"
                "2027-01-20T07:00:00Z,,GBP,HIGH,UK CPI,false\n"
                ",2027-02-04,EUR,HIGH,ECB Rate Decision,true\n",
                encoding="utf-8",
            )
            self.assertEqual(import_events_from_csv(csv_p, json_p), 2)
            self.assertEqual(import_events_from_csv(csv_p, json_p), 0)
            nf = NewsFilter.from_json(json_p)
            self.assertTrue(nf.is_blocked(datetime(2027, 1, 20, 7, 15, tzinfo=timezone.utc))[0])


if __name__ == "__main__":
    unittest.main()
