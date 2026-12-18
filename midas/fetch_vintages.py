"""Download one ALFRED vintage per (series, origin date) from the keyed FRED API when FRED_API_KEY is set,
else (or when the API fails) the free no-key CSV endpoints; cache on disk.
Usage: python fetch_vintages.py [workers]"""
import sys, os, time, io, json, concurrent.futures as cf, urllib.request, urllib.error, urllib.parse
from common import *

ALFRED = 'https://alfred.stlouisfed.org/graph/alfredgraph.csv?id={id}&vintage_date={d}&cosd={c}'
FRED = 'https://fred.stlouisfed.org/graph/fredgraph.csv?id={id}&cosd={c}'
API = 'https://api.stlouisfed.org/fred/series/observations?'
KEY = os.environ.get('FRED_API_KEY', '')     # with a key, the keyed API is tried first (the graph CSV endpoints can hang for hours)


UA = {'User-Agent': 'Mozilla/5.0 (gdpnow-replication)'}   # FRED's Akamai front end can refuse the bare Python-urllib agent


def get(url, tries=8):
    err = None
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None                      # no vintage that early (ICSA < 2009, NFCI < 2011)
            err = f'HTTP {e.code}'
        except Exception as e:
            err = f'{type(e).__name__}: {e}'
        print(f'try {i + 1}/{tries} failed ({err}): {url}', file=sys.stderr, flush=True)
        time.sleep(min(5 * 2 ** i, 60))          # ~4.5 min in all, so a brief FRED outage does not fail the run
    raise RuntimeError(f'{url} ({err})')


def api_csv(sid, vintage=None, tries=4):
    """Same two-column CSV as the graph endpoints (date, value; '.' for missing) from the keyed API, or None if the API has no
    such vintage or cannot be reached; the caller then falls back to the graph CSV. The key never appears in a message."""
    if not KEY:
        return None
    q = dict(series_id=sid, api_key=KEY, file_type='json', observation_start='1990-01-01')
    if vintage is not None:
        q.update(realtime_start=f'{vintage:%Y-%m-%d}', realtime_end=f'{vintage:%Y-%m-%d}')
    what = sid + (f' as of {vintage:%Y-%m-%d}' if vintage is not None else '')
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(API + urllib.parse.urlencode(q), headers=UA), timeout=60) as r:
                obs = json.load(r).get('observations', [])
            if not obs:
                return None
            return ('date,' + sid + '\n' + ''.join(f"{o['date']},{o['value']}\n" for o in obs)).encode()
        except urllib.error.HTTPError as e:
            if e.code in (400, 404):             # e.g. no ALFRED history for that date: let the graph endpoint decide
                return None
            err = f'HTTP {e.code}'
        except Exception as e:
            err = type(e).__name__
        print(f'API try {i + 1}/{tries} failed ({err}): {what}', file=sys.stderr, flush=True)
        time.sleep(5 * (i + 1))
    return None


def current_csv(sid):
    return api_csv(sid) or get(FRED.format(id=sid, c='1990-01-01'))


def job(sid, d):
    f = DATA / 'vint' / sid / f'{d:%Y%m%d}.csv'
    if f.exists():
        return 0
    c = '1990-01-01'
    b = api_csv(sid, d) or get(ALFRED.format(id=sid, d=d, c=c))
    if b is None:
        return 0
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b)
    return 1


def fetch_dates(dates, workers=16, refresh_current=False):
    """Vintages of every predictor, GDP and population as of each date (daily tracker)."""
    if refresh_current:                          # unrevised / fallback series are re-downloaded
        for sid in ('T10Y3M', 'ICSA', 'NFCI'):
            f = DATA / 'vint' / f'{sid}.csv'
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(current_csv(sid))
    jobs = [(s, d) for d in dates for s in VINTAGE_IDS + EXTRA_IDS]
    with cf.ThreadPoolExecutor(workers) as ex:
        return sum(ex.map(lambda j: job(*j), jobs))


if __name__ == '__main__':
    w = int(sys.argv[1]) if len(sys.argv) > 1 else 8
    ods = sorted({o[3] for o in origins()})
    jobs = [(s, d) for d in ods for s in VINTAGE_IDS + EXTRA_IDS]
    # unrevised daily spread: one download
    for sid in ('T10Y3M', 'ICSA', 'NFCI', 'POPTHM'):   # current (unrevised / fallback) series; POPTHM has no 2009-10-15 vintage
        f = DATA / 'vint' / f'{sid}.csv'
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(current_csv(sid))
    print(len(ods), 'origin dates;', len(jobs), 'downloads', flush=True)
    n = 0
    with cf.ThreadPoolExecutor(w) as ex:
        futs = [ex.submit(job, *j) for j in jobs]
        for i, fu in enumerate(cf.as_completed(futs)):
            n += fu.result()
            if i % 500 == 0:
                print(i, flush=True)
    print('done; new files', n)
