"""The run's data date (gdpnow/clock.py): the last business day whose 8:30 ET releases the run can include.

On 2026-12-01 GitHub started the Monday-evening run at 05:10 ET Tuesday; stamped with the Central date it was recorded as December 1
although it held November 30's data and ran before December 1's releases.
"""
import datetime as dt
import sys
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gdpnow import clock  # noqa: E402

ET = ZoneInfo('America/New_York')
UTC = dt.timezone.utc


def at(y, m, d, hh, mm, tz=ET):
    return dt.datetime(y, m, d, hh, mm, tzinfo=tz)


class DataDate(unittest.TestCase):
    def check(self, now, expected):
        self.assertEqual(clock.data_date(now), dt.date.fromisoformat(expected), now.isoformat())

    def test_delayed_run_before_releases_is_the_previous_business_day(self):
        self.check(at(2026, 12, 1, 10, 10, UTC), '2026-11-30')        # the mislabelled run: 05:10 ET Tuesday
        self.check(at(2026, 12, 1, 8, 29), '2026-11-30')

    def test_from_the_first_release_it_is_the_eastern_date(self):
        self.check(at(2026, 12, 1, 8, 30), '2026-12-01')
        self.check(at(2026, 12, 1, 18, 23, UTC), '2026-12-01')        # scheduled 13:23 ET
        self.check(at(2026, 12, 1, 23, 47, UTC), '2026-12-01')        # scheduled 18:47 ET

    def test_evening_run_delayed_past_midnight_keeps_its_day(self):
        self.check(at(2026, 11, 24, 5, 32, UTC), '2026-11-23')        # 00:32 ET Tuesday: Monday's data
        self.check(at(2026, 12, 2, 3, 0, UTC), '2026-12-01')          # 22:00 ET Tuesday (UTC already Wednesday)

    def test_weekends_and_holidays_roll_back(self):
        self.check(at(2026, 11, 29, 14, 0), '2026-11-27')             # Sunday -> Friday
        self.check(at(2026, 11, 30, 7, 0), '2026-11-27')              # Monday before 08:30 -> Friday
        self.check(at(2026, 11, 26, 15, 0), '2026-11-25')             # Thanksgiving -> Wednesday
        self.check(at(2027, 1, 1, 12, 0), '2026-12-31')               # New Year's Day -> Dec 31
        self.check(at(2026, 7, 6, 7, 0), '2026-07-02')                # Mon Jul 6 before 08:30; Fri Jul 3 is the observed holiday

    def test_never_in_the_future_in_central_time(self):
        start = at(2026, 1, 1, 0, 0, UTC)
        for h in range(0, 24 * 400, 7):
            now = start + dt.timedelta(hours=h)
            self.assertLessEqual(clock.data_date(now), now.astimezone(ZoneInfo('America/Chicago')).date())


if __name__ == '__main__':
    unittest.main()
