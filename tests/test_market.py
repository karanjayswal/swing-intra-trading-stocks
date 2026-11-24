"""nsetrader.market: IST clock, NSE holidays, session boundaries, trading-day arithmetic, ticks, ₹."""

import datetime
import json
import os
import shutil
import tempfile
import unittest
from datetime import date
from unittest import mock

from nsetrader import DATA_DIR, PROJECT_ROOT, market

FIX = os.path.join(PROJECT_ROOT, "tests", "fixtures", "data")
LIVE = os.environ.get("NSETRADER_LIVE") == "1"


def at(s):
    return market.parse_now(s)


class CalendarCase(unittest.TestCase):
    """Isolated cache (no refreshed holiday copy) and no pinned clock unless a test sets one."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        env = {k: v for k, v in os.environ.items() if not k.startswith("NSETRADER_")}
        env["NSETRADER_CACHE"] = self.tmp
        self.env = mock.patch.dict(os.environ, env, clear=True)
        self.env.start()
        market.reload_holidays()

    def tearDown(self):
        self.env.stop()
        market.reload_holidays()
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestClock(CalendarCase):
    def test_constants(self):
        self.assertEqual(market.IST.utcoffset(None), datetime.timedelta(hours=5, minutes=30))
        self.assertEqual((market.OPEN, market.CLOSE, market.ORB_END, market.ENTRY_START, market.ENTRY_END,
                          market.FLAT_BY),
                         (datetime.time(9, 15), datetime.time(15, 30), datetime.time(9, 30), datetime.time(9, 30),
                          datetime.time(14, 30), datetime.time(15, 15)))

    def test_now_ist_honours_env(self):
        os.environ["NSETRADER_NOW"] = "2026-11-25 10:16"
        n = market.now_ist()
        self.assertEqual(n.isoformat(), "2026-11-25T10:16:00+05:30")
        os.environ["NSETRADER_NOW"] = "2026-11-25T10:16:30"
        self.assertEqual(market.now_ist().second, 30)
        os.environ["NSETRADER_NOW"] = "2026-11-25"
        self.assertEqual(market.now_ist().strftime("%H:%M"), "09:00")
        os.environ["NSETRADER_NOW"] = "next tuesday"
        with self.assertRaises(ValueError):
            market.now_ist()
        del os.environ["NSETRADER_NOW"]
        self.assertEqual(market.now_ist().utcoffset(), datetime.timedelta(hours=5, minutes=30))

    def test_to_ist(self):
        d = market.to_ist(1795427700)  # Moneycontrol 5m bar on 23 Nov 2026
        self.assertEqual(d.isoformat(), "2026-11-23T15:25:00+05:30")
        self.assertEqual(market.as_ist(datetime.datetime(2026, 11, 23, 4, 0, tzinfo=datetime.timezone.utc)).hour, 9)
        self.assertEqual(market.as_ist(datetime.datetime(2026, 11, 23, 9, 30)).utcoffset().seconds, 19800)


class TestHolidays(CalendarCase):
    def test_bundled_file_shape(self):
        with open(os.path.join(DATA_DIR, "nse_holidays.json"), encoding="utf-8") as fh:
            doc = json.load(fh)
        self.assertIn("holiday-master", doc["source"])
        self.assertEqual(doc["fetched"], "2026-11-24")
        self.assertEqual(len(doc["years"]["2026"]), 20)
        self.assertEqual(doc["years"]["2026"][0], {"date": "2026-01-15", "name": "Municipal Corporation Election - Maharashtra"})

    def test_bundled_matches_nse_dump(self):
        with open(os.path.join(PROJECT_ROOT, "docs", "nse_holiday_master_2026-11-24.json"), encoding="utf-8") as fh:
            years = market.parse_holiday_master(json.load(fh), "CM")
        with open(os.path.join(DATA_DIR, "nse_holidays.json"), encoding="utf-8") as fh:
            bundled = json.load(fh)["years"]
        self.assertEqual({"2026": bundled["2026"]}, years)
        self.assertEqual(set(bundled), {"2024", "2025", "2026"})      # 2024 and 2025 from NSE's older lists

    def test_older_years_2024_2025(self):
        # checked against real daily bars: no NSE session on these weekdays
        for d in ("2024-12-25", "2025-02-26", "2025-03-14", "2025-03-31", "2025-04-10", "2025-04-14", "2025-04-18",
                  "2025-05-01", "2025-08-15", "2025-08-27", "2025-10-02", "2025-10-21", "2025-10-22", "2025-11-05",
                  "2025-12-25", "2024-05-20", "2024-11-20"):
            self.assertFalse(market.is_trading_day(d), d)
        self.assertTrue(market.is_muhurat("2025-10-21"))          # Diwali Muhurat: treated as closed
        self.assertTrue(market.is_muhurat("2024-11-01"))
        self.assertEqual(market.trading_days_between(date(2025, 12, 20), date(2025, 12, 31)), 7)
        self.assertIsNone(market.holiday_warning(2025))
        self.assertTrue(market.is_trading_day(date(2025, 10, 23)))

    def test_known_dates(self):
        self.assertFalse(market.is_trading_day(date(2026, 11, 24)))
        self.assertEqual(market.holiday_name("2026-11-24"), "Prakash Gurpurb Sri Guru Nanak Dev")
        self.assertFalse(market.is_trading_day(date(2026, 1, 15)))
        self.assertEqual(market.holiday_name(date(2026, 1, 15)), "Municipal Corporation Election - Maharashtra")
        self.assertTrue(market.is_trading_day(date(2026, 11, 23)))
        self.assertTrue(market.is_trading_day(date(2026, 11, 25)))
        self.assertIsNone(market.holiday_name(date(2026, 11, 23)))
        self.assertTrue(market.is_muhurat(date(2026, 11, 8)))
        self.assertEqual(market.known_years(), {2024, 2025, 2026})
        self.assertEqual(len(market.holidays(2026)), 20)
        self.assertEqual(market.holidays(2027), {})

    def test_weekends(self):
        self.assertFalse(market.is_trading_day(date(2026, 11, 21)))  # Saturday
        self.assertFalse(market.is_trading_day(date(2026, 11, 22)))  # Sunday
        self.assertFalse(market.is_trading_day(date(2027, 1, 2)))    # Saturday, unknown year

    def test_unknown_year_uses_weekdays(self):
        self.assertTrue(market.is_trading_day(date(2027, 1, 26)))     # no 2027 list yet
        self.assertEqual(market.holiday_warning(2027), "NSE has not published the 2027 holiday list yet")
        self.assertIsNone(market.holiday_warning(2026))

    def test_refresh_writes_cache_and_merges(self):
        with open(os.path.join(FIX, "nse_holiday_master_CM_20261124.json"), encoding="utf-8") as fh:
            payload = json.load(fh)
        payload["CM"].append({"tradingDate": "26-Jan-2027", "weekDay": "Tuesday", "description": "Republic Day"})
        os.environ["NSETRADER_NOW"] = "2026-11-24 10:00"
        with mock.patch("nsetrader.net.fetch_json", return_value=payload) as fj:
            summary = market.refresh_holidays()
        self.assertIn("holiday-master?type=trading", fj.call_args[0][0])
        self.assertEqual(summary["years"], {"2026": 20, "2027": 1})
        self.assertEqual(summary["added"], ["2027-01-26"])
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "nse_holidays.json")))
        self.assertEqual(market.known_years(), {2024, 2025, 2026, 2027})
        self.assertFalse(market.is_trading_day(date(2027, 1, 26)))
        self.assertFalse(market.is_trading_day(date(2026, 11, 24)))   # bundled years still there
        self.assertFalse(market.is_trading_day(date(2025, 12, 25)))
        market.reload_holidays()
        self.assertEqual(market.known_years(), {2024, 2025, 2026, 2027})   # read back from .cache

    def test_refresh_rejects_bad_payload(self):
        with mock.patch("nsetrader.net.fetch_json", return_value={"FO": []}):
            with self.assertRaises(ValueError):
                market.refresh_holidays()
        self.assertEqual(market.known_years(), {2024, 2025, 2026})


class TestTradingDays(CalendarCase):
    def test_next_and_prev(self):
        self.assertEqual(market.next_trading_day(date(2026, 11, 23)), date(2026, 11, 25))  # over the holiday
        self.assertEqual(market.next_trading_day(date(2026, 11, 20)), date(2026, 11, 23))  # over the weekend
        self.assertEqual(market.next_trading_day(date(2026, 12, 24)), date(2026, 12, 28))  # Christmas Fri + weekend
        self.assertEqual(market.prev_trading_day(date(2026, 11, 25)), date(2026, 11, 23))
        self.assertEqual(market.prev_trading_day(date(2026, 1, 27)), date(2026, 1, 23))   # Republic Day Mon
        self.assertEqual(market.next_trading_day(date(2026, 11, 20), 3), date(2026, 11, 26))

    def test_add_trading_days(self):
        self.assertEqual(market.add_trading_days(date(2026, 11, 25), 0), date(2026, 11, 25))
        self.assertEqual(market.add_trading_days(date(2026, 11, 25), 2), date(2026, 11, 27))
        self.assertEqual(market.add_trading_days(date(2026, 11, 25), 4), date(2026, 12, 1))   # §6.1 horizon end
        self.assertEqual(market.add_trading_days(date(2026, 11, 24), 0), date(2026, 11, 25))  # holiday rolls on
        self.assertEqual(market.add_trading_days(date(2026, 11, 24), 1), date(2026, 11, 25))
        self.assertEqual(market.add_trading_days(date(2026, 11, 25), -1), date(2026, 11, 23))

    def test_between(self):
        self.assertEqual(market.trading_days_between(date(2026, 11, 20), date(2026, 11, 25)), 2)
        self.assertEqual(market.trading_days_between(date(2026, 11, 25), date(2026, 11, 20)), -2)
        self.assertEqual(market.trading_days_between(date(2026, 11, 23), date(2026, 11, 23)), 0)
        self.assertEqual(len(market.trading_days(date(2026, 11, 16), date(2026, 11, 27))), 9)
        self.assertEqual(market.last_completed_session(at("2026-11-24 10:00")), date(2026, 11, 23))
        self.assertEqual(market.last_completed_session(at("2026-11-23 15:29")), date(2026, 11, 20))
        self.assertEqual(market.last_completed_session(at("2026-11-23 15:30")), date(2026, 11, 23))

    def test_flat_by_and_continuous_end(self):
        self.assertEqual(market.flat_by(date(2026, 12, 4)), datetime.time(15, 5))
        self.assertEqual(market.flat_by("2026-12-07"), datetime.time(15, 15))
        self.assertEqual(market.flat_by(date(2026, 8, 3)), datetime.time(15, 5))    # first closing-auction day
        self.assertEqual(market.flat_by(date(2026, 7, 31)), datetime.time(15, 15))  # before the CAS: 15:15
        self.assertEqual(market.flat_by(date(2026, 7, 1)), datetime.time(15, 15))
        self.assertEqual(market.flat_by(date(2025, 11, 24)), datetime.time(15, 15))
        self.assertEqual(market.continuous_end(date(2026, 11, 23)), datetime.time(15, 15))
        self.assertEqual(market.continuous_end(date(2026, 11, 23), fo=False), datetime.time(15, 30))
        self.assertEqual(market.continuous_end(date(2026, 7, 31)), datetime.time(15, 30))   # before the CAS
        self.assertEqual(market.continuous_end(date(2026, 12, 7)), datetime.time(15, 30))
        self.assertEqual((market.CAS_START, market.CAS_REVISED), (date(2026, 8, 3), date(2026, 12, 7)))

    def test_session_slots(self):
        s5 = market.session_slots(5)
        self.assertEqual(len(s5), 75)
        self.assertEqual((s5[0], s5[1], s5[-1]), (datetime.time(9, 15), datetime.time(9, 20), datetime.time(15, 25)))
        self.assertEqual(len(market.session_slots(15)), 25)
        self.assertEqual(len(market.session_slots(1)), 375)
        self.assertEqual(market.session_slots(60)[-1], datetime.time(15, 15))


class TestSessionStatus(CalendarCase):
    KEYS = {"now", "date", "state", "holiday_name", "open", "close", "flat_by", "entry_window", "in_entry_window",
            "minutes_to_flat_by", "next_open", "next_session_date", "holidays_known_through", "warnings"}

    def st(self, s):
        return market.session_status(at(s))

    def test_shape(self):
        st = self.st("2026-11-25 10:16")
        self.assertTrue(self.KEYS <= set(st))
        self.assertEqual((st["open"], st["close"], st["flat_by"], st["entry_window"]),
                         ("09:15", "15:30", "15:05", ["09:30", "14:30"]))   # closing-auction era
        self.assertEqual(self.st("2026-12-08 10:16")["flat_by"], "15:15")
        self.assertEqual(st["holidays_known_through"], "2026-12-31")
        self.assertEqual(st["now"], "2026-11-25T10:16:00+05:30")
        json.dumps(st)

    def test_boundaries(self):
        # from 2026-12-07 every day trade is flat by 15:15
        cases = [("09:14", "pre_open", False, None), ("09:15", "open", False, 360), ("09:29", "open", False, 346),
                 ("09:30", "open", True, 345), ("14:29", "open", True, 46), ("14:30", "open", False, 45),
                 ("15:14", "open", False, 1), ("15:15", "open", False, 0), ("15:29", "open", False, 0),
                 ("15:30", "closed", False, None), ("23:59", "closed", False, None)]
        for hhmm, state, window, mins in cases:
            st = self.st("2026-12-08 " + hhmm)
            self.assertEqual((st["state"], st["in_entry_window"], st["minutes_to_flat_by"]), (state, window, mins), hhmm)
        # before 2026-12-07 (stocks with derivatives stop at 15:15, brokers square off from 15:05)
        for hhmm, state, window, mins in [("09:15", "open", False, 350), ("14:30", "open", False, 35),
                                           ("15:04", "open", False, 1), ("15:05", "open", False, 0),
                                           ("15:15", "open", False, 0), ("15:30", "closed", False, None)]:
            st = self.st("2026-11-25 " + hhmm)
            self.assertEqual((st["state"], st["in_entry_window"], st["minutes_to_flat_by"], st["flat_by"]),
                             (state, window, mins, "15:05"), hhmm)
        self.assertEqual(self.st("2026-11-25 09:14")["next_open"], "2026-11-25T09:15:00+05:30")
        self.assertEqual(self.st("2026-11-25 09:15")["next_open"], "2026-11-26T09:15:00+05:30")

    def test_holiday_and_weekend(self):
        st = self.st("2026-11-24 10:00")
        self.assertEqual((st["state"], st["holiday_name"]), ("holiday", "Prakash Gurpurb Sri Guru Nanak Dev"))
        self.assertEqual(st["next_open"], "2026-11-25T09:15:00+05:30")
        self.assertFalse(st["in_entry_window"])
        self.assertIsNone(st["minutes_to_flat_by"])
        self.assertEqual(self.st("2026-01-15 11:00")["state"], "holiday")
        self.assertEqual(self.st("2026-11-21 11:00")["state"], "weekend")
        st = self.st("2026-11-08 18:30")  # Diwali Laxmi Pujan, Sunday, Muhurat
        self.assertEqual(st["state"], "weekend")
        self.assertTrue(any("Muhurat" in w for w in st["warnings"]))

    def test_next_open_across_holiday_and_weekend(self):
        st = self.st("2026-12-24 15:45")
        self.assertEqual((st["state"], st["next_open"], st["next_session_date"]),
                         ("closed", "2026-12-28T09:15:00+05:30", "2026-12-28"))
        st = self.st("2026-11-23 16:00")
        self.assertEqual(st["next_open"], "2026-11-25T09:15:00+05:30")
        self.assertEqual(st["last_session_date"], "2026-11-23")

    def test_unknown_year_warning(self):
        st = self.st("2026-12-31 16:00")
        self.assertEqual(st["next_open"], "2027-01-01T09:15:00+05:30")
        self.assertIn("NSE has not published the 2027 holiday list yet", st["warnings"])
        st = self.st("2027-01-04 10:00")
        self.assertEqual(st["state"], "open")
        self.assertEqual(st["warnings"], ["NSE has not published the 2027 holiday list yet"])
        self.assertEqual(self.st("2026-11-25 10:00")["warnings"], [])

    def test_env_clock(self):
        os.environ["NSETRADER_NOW"] = "2026-11-24 10:00"
        self.assertEqual(market.session_status()["state"], "holiday")


class TestTicks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        market.reload_tick_sizes(market.TICK_FILE)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, doc):
        p = os.path.join(self.tmp, "tick_sizes.json")
        with open(p, "w") as fh:
            fh.write(doc if isinstance(doc, str) else json.dumps(doc))
        market.reload_tick_sizes(p)

    def test_default_without_file(self):
        market.reload_tick_sizes(os.path.join(self.tmp, "missing.json"))
        self.assertEqual(market.tick_size(10), 0.05)
        self.assertEqual(market.tick_size(25000), 0.05)

    def test_bands(self):
        self.write({"as_of": "2026-11-24", "source": "test", "default": 0.05,
                    "bands": [{"max_price": 250, "tick": 0.01}, {"max_price": None, "tick": 0.05}]})
        self.assertEqual(market.tick_size(249.99), 0.01)
        self.assertEqual(market.tick_size(250), 0.05)      # max_price is exclusive
        self.assertEqual(market.tick_size(3456.7), 0.05)
        self.assertEqual(market.round_to_tick(101.234, "up"), 101.24)
        self.assertEqual(market.round_to_tick(101.239, "down"), 101.23)
        self.assertEqual(market.round_to_tick(249.995, "up"), 250.0)   # crosses into the 0.05 band

    def test_bands_without_open_end_use_default(self):
        self.write({"default": 0.1, "bands": [{"max_price": 100, "tick": 0.01}]})
        self.assertEqual(market.tick_size(50), 0.01)
        self.assertEqual(market.tick_size(150), 0.1)

    def test_empty_bands_and_malformed(self):
        self.write({"default": 0.1, "bands": []})
        self.assertEqual(market.tick_size(5), 0.1)
        self.write("{not json")
        self.assertEqual(market.tick_size(5), 0.05)
        self.write({"default": 0.05, "bands": [{"max_price": 10}]})
        self.assertEqual(market.tick_size(5), 0.05)

    def test_rounding_directions(self):
        market.reload_tick_sizes(os.path.join(self.tmp, "missing.json"))
        self.assertEqual(market.round_to_tick(3456.72, "up"), 3456.75)
        self.assertEqual(market.round_to_tick(3456.72, "down"), 3456.70)
        self.assertEqual(market.round_to_tick(3456.72), 3456.70)
        self.assertEqual(market.round_to_tick(3456.725), 3456.75)
        self.assertEqual(market.round_to_tick(3460.0, "up"), 3460.0)
        self.assertEqual(market.round_to_tick(3380.0, "down"), 3380.0)
        self.assertEqual(market.round_to_tick(0.1 + 0.2, "up"), 0.3)       # float noise does not add a tick
        self.assertEqual(market.round_to_tick(1.15 * 3, "down"), 3.45)
        self.assertEqual(market.round_to_tick(100.03, "up", tick=0.01), 100.03)
        with self.assertRaises(ValueError):
            market.round_to_tick(10, "sideways")
        with self.assertRaises(ValueError):
            market.round_to_tick(-1)


    def test_month_end_tick_reference(self):
        # NSE fixes the month's tick from the previous month-end close (tick_sizes.json note 2):
        # CARBORUNIV closed Rs 1,030.30 on 30-Oct-2026, so in November it ticks at Rs 0.10 even at Rs 977
        market.reload_tick_sizes(market.TICK_FILE)
        self.assertEqual(market.tick_size(977.1), 0.05)
        self.assertEqual(market.tick_size(977.1, 1030.3), 0.10)
        self.assertEqual(market.round_to_tick(957.57, "down", ref_close=1030.3), 957.5)
        self.assertEqual(market.round_to_tick(977.12, "up", ref_close=1030.3), 977.2)
        self.assertEqual(market.tick_size(1132.65, 961.85), 0.10)     # the larger tick is always valid
        with market.tick_reference(1030.3):
            self.assertEqual(market.round_to_tick(957.57, "down"), 957.5)
            self.assertEqual(market.tick_size(500), 0.10)
            with market.tick_reference(None):
                self.assertEqual(market.round_to_tick(957.57, "down"), 957.55)
        self.assertEqual(market.round_to_tick(957.57, "down"), 957.55)  # restored after the block

    def test_month_end_close(self):
        class S:
            def __init__(self, rows):
                self.rows = rows
                self.c = [c for _d, c in rows]

            def __len__(self):
                return len(self.rows)

            def date(self, i):
                return self.rows[i][0]
        s = S([(date(2026, 10, 29), 1010.0), (date(2026, 10, 30), 1030.3), (date(2026, 11, 2), 1001.0),
               (date(2026, 11, 23), 977.1)])
        self.assertEqual(market.month_end_close(s, "2026-11-25"), 1030.3)
        self.assertEqual(market.month_end_close(s, date(2026, 12, 1)), 977.1)
        self.assertIsNone(market.month_end_close(s, "2027-02-01"))     # no bar in January
        self.assertIsNone(market.month_end_close(None, "2026-11-25"))


class TestMoney(unittest.TestCase):
    def test_indian_grouping(self):
        self.assertEqual(market.format_inr(123456.7), "₹1,23,456.70")
        self.assertEqual(market.format_inr(1234567.5), "₹12,34,567.50")
        self.assertEqual(market.format_inr(100000, 0), "₹1,00,000")
        self.assertEqual(market.format_inr(999.995), "₹1,000.00")
        self.assertEqual(market.format_inr(12.5), "₹12.50")
        self.assertEqual(market.format_inr(-1185.4), "-₹1,185.40")
        self.assertEqual(market.format_indian(1234567890, 0), "1,23,45,67,890")


@unittest.skipUnless(LIVE, "live network checks need NSETRADER_LIVE=1")
class TestLive(CalendarCase):
    def test_refresh_holidays_from_nse(self):
        summary = market.refresh_holidays()
        self.assertGreaterEqual(summary["years"].get("2026", 0), 20)
        self.assertFalse(market.is_trading_day(date(2026, 11, 24)))


if __name__ == "__main__":
    unittest.main()
