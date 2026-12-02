"""The run's data date: the last US business day whose 8:30 ET data releases the run can include.

A run stamps its record with the day of the data it read, not the day the runner happened to start: GitHub starts scheduled runs
hours late, and a run started at 05:00 ET on day D (before D's releases) holds day D-1's data. So the data date is the Eastern date
if the run starts at or after 08:30 ET (the first releases), else the previous day; weekends and US federal holidays roll back to
the business day before. FRED/ALFRED real-time dates are US Central and a real-time date in the future is rejected (HTTP 400); the
data date never is: from 08:30 ET on, the Central date is the Eastern date.
"""
import datetime as dt
from functools import lru_cache
from zoneinfo import ZoneInfo

ET = ZoneInfo('America/New_York')
FIRST_RELEASE = dt.time(8, 30)


@lru_cache(maxsize=None)
def _holidays(year):
    from pandas.tseries.holiday import USFederalHolidayCalendar
    return {d.date() for d in USFederalHolidayCalendar().holidays(f'{year - 1}-12-01', f'{year}-12-31')}


def data_date(now=None):
    """Data date for a run starting at `now` (timezone-aware; default the current time)."""
    t = (now or dt.datetime.now(dt.timezone.utc)).astimezone(ET)
    d = t.date() if t.time() >= FIRST_RELEASE else t.date() - dt.timedelta(days=1)
    hol = _holidays(d.year)
    while d.weekday() >= 5 or d in hol:
        d -= dt.timedelta(days=1)
    return d


def today():
    """The as-of date of a run started now (`data_date`). Kept under this name for the stages that default to it."""
    return data_date()


def started_at():
    """The run's start time, UTC ISO, for the record."""
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')
