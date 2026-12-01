"""nsetrader.us.market: New York clock and DST, NYSE holidays and early closes, sessions, dollars."""

import datetime as dt
import os
import re
import unittest
from datetime import date, time
from unittest import mock

from nsetrader import PROJECT_ROOT
from nsetrader.us import market as um

UTC = dt.timezone.utc


class TestClock(unittest.TestCase):
    def test_dst_edges_2026(self):
        # spring forward: Sun 8 Mar 2026 02:00 EST -> 03:00 EDT
        self.assertEqual(dt.datetime(2026, 3, 6, 16, 0, tzinfo=um.ET).astimezone(UTC).hour, 21)   # EST
        self.assertEqual(dt.datetime(2026, 3, 9, 9, 30, tzinfo=um.ET).astimezone(UTC).hour, 13)   # EDT
        # fall back: Sun 1 Nov 2026
        self.assertEqual(dt.datetime(2026, 10, 30, 9, 30, tzinfo=um.ET).astimezone(UTC).hour, 13)
        self.assertEqual(dt.datetime(2026, 11, 2, 9, 30, tzinfo=um.ET).astimezone(UTC).hour, 14)

    def test_open_in_ist_moves_with_dst(self):
        summer = um.to_ist(dt.datetime(2026, 7, 1, 9, 30, tzinfo=um.ET))
        winter = um.to_ist(dt.datetime(2026, 12, 1, 9, 30, tzinfo=um.ET))
        self.assertEqual(summer.strftime("%H:%M"), "19:00")
        self.assertEqual(winter.strftime("%H:%M"), "20:00")
        self.assertEqual(um.format_et_ist(dt.datetime(2026, 12, 1, 9, 30, tzinfo=um.ET)),
                         "Tue 1 Dec 09:30 ET (20:00 IST)")
        # the close lands on the next IST day
        self.assertEqual(um.format_et_ist(dt.datetime(2026, 12, 1, 16, 0, tzinfo=um.ET)),
                         "Tue 1 Dec 16:00 ET (Wed 2 Dec 02:30 IST)")

    def test_builtin_rule_matches_zoneinfo(self):
        rule = um._USEastern()
        t = dt.datetime(2026, 1, 1, tzinfo=UTC)
        while t < dt.datetime(2028, 1, 1, tzinfo=UTC):
            a = t.astimezone(rule)
            b = t.astimezone(um.ET)
            self.assertEqual(a.utcoffset(), b.utcoffset(), t)
            self.assertEqual(a.replace(tzinfo=None), b.replace(tzinfo=None), t)
            t += dt.timedelta(hours=7)
        # local wall times on both sides of the switches
        for y, m, d, h, off in ((2026, 3, 8, 1, -5), (2026, 3, 8, 3, -4), (2026, 11, 1, 3, -5), (2027, 3, 14, 12, -4)):
            self.assertEqual(dt.datetime(y, m, d, h, tzinfo=rule).utcoffset(), dt.timedelta(hours=off))

    def test_parse_now(self):
        self.assertEqual(um.parse_now("2026-12-01 10:00").strftime("%Y-%m-%d %H:%M %z"), "2026-12-01 10:00 -0500")
        self.assertEqual(um.parse_now("2026-12-01 20:30 IST").strftime("%H:%M"), "10:00")
        self.assertEqual(um.parse_now("2026-12-01T15:00Z").strftime("%H:%M"), "10:00")
        self.assertEqual(um.parse_now("2026-07-01 09:30").utcoffset(), dt.timedelta(hours=-4))
        with self.assertRaises(ValueError):
            um.parse_now("tomorrow")

    def test_env_pin(self):
        with mock.patch.dict(os.environ, {"NSETRADER_US_NOW": "2026-12-24 12:00"}):
            self.assertEqual(um.now_et().date(), date(2026, 12, 24))


class TestCalendar(unittest.TestCase):
    def test_holidays_match_nyse(self):
        h26 = um.holidays(2026)
        self.assertEqual(len(h26), 10)
        for d in ("2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19", "2026-07-03",
                  "2026-09-07", "2026-11-26", "2026-12-25"):
            self.assertIn(date.fromisoformat(d), h26)
        h27 = um.holidays(2027)
        self.assertEqual(len(h27), 10)
        for d in ("2027-06-18", "2027-07-05", "2027-12-24", "2027-03-26"):
            self.assertIn(date.fromisoformat(d), h27)
        self.assertNotIn(date(2027, 12, 31), um.holidays())   # New Year 2028 (a Saturday) not observed
        self.assertEqual(set(um.early_closes(2026)), {date(2026, 11, 27), date(2026, 12, 24)})
        self.assertEqual(set(um.early_closes(2027)), {date(2027, 11, 26)})
        self.assertTrue({2026, 2027} <= um.known_years())

    def test_sessions(self):
        self.assertEqual(um.session(date(2026, 12, 1)), (time(9, 30), time(16, 0)))
        self.assertEqual(um.session(date(2026, 11, 27)), (time(9, 30), time(13, 0)))
        self.assertIsNone(um.session(date(2026, 11, 26)))     # Thanksgiving
        self.assertIsNone(um.session(date(2026, 12, 5)))      # Saturday
        self.assertEqual(um.next_trading_day(date(2026, 12, 24)), date(2026, 12, 28))
        self.assertEqual(um.prev_trading_day(date(2026, 11, 27)), date(2026, 11, 25))
        self.assertEqual(um.add_trading_days(date(2026, 12, 1), 9), date(2026, 12, 14))
        self.assertEqual(um.add_trading_days(date(2026, 12, 5), 0), date(2026, 12, 7))
        self.assertEqual(len(um.trading_days(date(2026, 12, 21), date(2027, 1, 4))), 9)

    def test_last_completed_session(self):
        self.assertEqual(um.last_completed_session("2026-12-01 10:00"), date(2026, 11, 30))
        self.assertEqual(um.last_completed_session("2026-12-01 16:00"), date(2026, 12, 1))
        self.assertEqual(um.last_completed_session("2026-11-27 13:05"), date(2026, 11, 27))  # early close
        self.assertEqual(um.last_completed_session("2026-11-27 12:59"), date(2026, 11, 25))
        self.assertEqual(um.last_completed_session("2026-12-06 12:00"), date(2026, 12, 4))   # Sunday

    def test_market_status(self):
        s = um.market_status("2026-12-01 10:00")
        self.assertEqual(s["state"], "open")
        self.assertEqual(s["close_et"], "16:00")
        s = um.market_status("2026-12-01 08:00")
        self.assertEqual((s["state"], s["reason"]), ("closed", "pre-market"))
        self.assertTrue(s["next_open_et"].startswith("2026-12-01T09:30"))
        self.assertTrue(s["next_open_ist"].startswith("2026-12-01T20:00"))
        s = um.market_status("2026-11-26 11:00")
        self.assertEqual(s["state"], "holiday")
        self.assertIn("Thanksgiving", s["reason"])
        s = um.market_status("2026-11-27 13:30")
        self.assertEqual((s["state"], s["reason"]), ("closed", "after the close"))
        self.assertEqual(s["early_close"], "day after Thanksgiving")
        s = um.market_status("2026-12-05 12:00")
        self.assertEqual((s["state"], s["reason"]), ("closed", "weekend"))
        self.assertIn("Mon 7 Dec 09:30 ET (20:00 IST)", s["text"])

    def test_unknown_year_warns(self):
        self.assertIsNone(um.calendar_warning(date(2027, 5, 3)))
        self.assertIn("2031", um.calendar_warning(date(2031, 1, 2)))
        self.assertTrue(um.is_trading_day(date(2031, 1, 1)))     # weekday, unknown year


class TestMoney(unittest.TestCase):
    def test_format_usd(self):
        self.assertEqual(um.format_usd(1234.56), "$1,234.56")
        self.assertEqual(um.format_usd(1234567.5), "$1,234,567.50")
        self.assertEqual(um.format_usd(-12.3), "-$12.30")
        self.assertEqual(um.format_usd(0.4, 0), "$0")
        self.assertEqual(um.format_usd(None), "n/a")


class TestIsolation(unittest.TestCase):
    def test_nse_modules_do_not_import_us(self):
        root = os.path.join(PROJECT_ROOT, "nsetrader")
        rx = re.compile(r"^\s*(from\s+nsetrader\.us\b|from\s+nsetrader\s+import\s+[^\n]*\bus\b|import\s+nsetrader\.us\b)", re.M)
        for name in os.listdir(root):
            if name.endswith(".py"):
                with open(os.path.join(root, name), encoding="utf-8") as fh:
                    self.assertIsNone(rx.search(fh.read()), name)

    def test_nse_constants_untouched(self):
        from nsetrader import market as nse
        import nsetrader.us  # noqa: F401
        self.assertEqual((nse.OPEN, nse.CLOSE, nse.FLAT_BY), (time(9, 15), time(15, 30), time(15, 15)))
        self.assertEqual(nse.IST.utcoffset(None), dt.timedelta(hours=5, minutes=30))


if __name__ == "__main__":
    unittest.main()
