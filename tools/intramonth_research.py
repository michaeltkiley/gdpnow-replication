"""Research: how should daily and weekly series enter the factor for a month still under way?

Run in CI after stage 02 for ASOF (needs data/<asof>_public_inputs.pkl). Writes out/intramonth.*.

For each test month t (2021-07..2026-10) and day d of that month (5, 10, 20), the panel is the production panel plus the timely
daily/weekly series below, with
  * months before t-1 complete,
  * month t-1 reported only by the early series (surveys, claims, the daily/weekly series' full-month averages),
  * month t reported only by the daily/weekly series, built from the observations published by day d (per-series publication lag), as
      complete  - not at all (month t is the factor model's AR forecast; the current approach),
      mtd       - the month-to-date average,
      carry     - month-to-date average for the days covered plus the latest value for the rest of the month (k/N * mtd + (1-k/N) * last),
      trail     - the average of the last 30 calendar days (about 22 business days).
The month-t factor (no shrink) is compared with GDPNow's factor for month t (workbook) and with our full-data factor.
"""
import io
import json
import os
import sys
import time
import warnings
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

os.environ.setdefault('OMP_NUM_THREADS', '1')
os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
warnings.filterwarnings('ignore')
from gdpnow import factor as FC, inputs, public_data as P, store  # noqa: E402

ASOF = sys.argv[1] if len(sys.argv) > 1 else '2026-12-02'
OUT = ROOT / 'out'
OUT.mkdir(exist_ok=True)
TEST = ('2021-07-31', '2026-10-31')
DAYS = (5, 10, 20)
METHODS = ('mtd', 'carry', 'trail')
MONTH0 = pd.Timestamp(ASOF).to_period('M').to_timestamp()
# (id, transform, days from an observation's date to its publication)
DAILY = [('NFCI', 'lev', 5), ('ANFCI', 'lev', 5), ('STLFSI4', 'lev', 6), ('VIXCLS', 'lev', 1), ('BAA10Y', 'lev', 1),
         ('CCSA', 'dl', 12), ('WEI', 'lev', 5), ('USEPUINDXD', 'lev', 1), ('NEWS', 'lev', 7)]
NEWS_URL = 'https://www.frbsf.org/wp-content/uploads/news_sentiment_data.xlsx'
LOGF = open(OUT / 'intramonth_log.txt', 'w')


def log(*a):
    s = ' '.join(str(x) for x in a)
    print(s, flush=True)
    LOGF.write(s + '\n')
    LOGF.flush()


def tf(s, kind):
    return s if kind == 'lev' else (s.diff() if kind == 'd' else 1200 * np.log(s / s.shift(1)))


def raw_series(sid):
    if sid == 'NEWS':
        d = pd.read_excel(io.BytesIO(P.get_bytes(NEWS_URL)), sheet_name='Data')
        return pd.Series(d.iloc[:, 1].to_numpy(), index=pd.to_datetime(d.iloc[:, 0])).astype(float).dropna().sort_index()
    return P._alfred_get(sid, ASOF).dropna().sort_index()


def month_value(s, t, d, lag, method):
    """Month-t value of raw daily/weekly series s on day d of month t."""
    start = t.to_period('M').to_timestamp()
    cutoff = start + pd.Timedelta(days=d - 1 - lag)
    seen = s[s.index <= cutoff]
    if seen.empty:
        return np.nan
    inm = seen[seen.index >= start]
    if method == 'mtd':
        return inm.mean() if len(inm) else np.nan
    if method == 'trail':
        return seen[seen.index > cutoff - pd.Timedelta(days=30)].mean()
    n = t.days_in_month
    k = max(0, min(n, (cutoff - start).days + 1))
    last = seen.iloc[-1]
    return (k / n * inm.mean() + (1 - k / n) * last) if len(inm) else last


# Globals for the worker processes (fork): set in main() before the pool starts.
G = {}


def run_case(case):
    method, d, t = case
    full, early, cols = G['full'], G['early'], G['cols']
    t1 = t - pd.offsets.MonthEnd(1)
    q = full.loc[:t].copy()
    q.loc[t1, [c for c in q.columns if c not in early]] = np.nan
    q.loc[t, :] = np.nan
    if method != 'complete':
        for sid, kind, lag in DAILY:
            if sid not in G['raw']:
                continue
            v = month_value(G['raw'][sid], t, d, lag, method)
            prev = G['monthly'][sid].get(t1, np.nan)
            q.loc[t, cols[sid]] = v if kind == 'lev' else (v - prev if kind == 'd' else 1200 * np.log(v / prev))
    try:
        r = FC.estimate(q, t, shrink=False)
    except Exception as e:
        return case, np.nan, np.nan, str(e)
    f = r.factor
    pred = float(np.dot(r.rho, f.loc[:t1].iloc[[-1, -2, -3]].to_numpy()))
    return case, float(f[t]), pred, ''


def metrics(est, pred, tru):
    est, pred, tru = map(np.asarray, (est, pred, tru))
    ok = ~(np.isnan(est) | np.isnan(tru) | np.isnan(pred))
    est, pred, tru = est[ok], pred[ok], tru[ok]
    x, y = est - pred, tru - pred
    out = {'n': int(ok.sum()), 'rmse': float(np.sqrt(((est - tru) ** 2).mean())), 'rmse_pred': float(np.sqrt(((pred - tru) ** 2).mean()))}
    if (x * x).sum() > 1e-12:
        slope = float((x * y).sum() / (x * x).sum())
        w = min(max(slope, 0.0), 1.0)
        out.update(slope=slope, corr=float(np.corrcoef(x, y)[0, 1]), rmse_shrunk_opt=float(np.sqrt(((pred + w * x - tru) ** 2).mean())))
    return out


def main():
    t0 = time.time()
    import pickle
    con = store.connect()
    inp, panel0, _, _ = pickle.load(open(ROOT / 'data' / f'{ASOF.replace("-", "")}_public_inputs.pkl', 'rb'))['bundle']
    last = panel0.dropna(how='all').index.max()
    early0 = list(panel0.loc[last].dropna().index)
    truth = inputs.from_workbook(con, store.latest_vintage(con)).factor
    raw, monthly, cols = {}, {}, {}
    full = panel0.copy()
    for sid, kind, lag in DAILY:
        try:
            s = raw_series(sid)
        except Exception as e:
            log('failed', sid, e)
            continue
        raw[sid] = s
        m = s[s.index < MONTH0].resample('ME').mean()
        monthly[sid] = m
        cols[sid] = f'{sid}:{kind}'
        full[cols[sid]] = tf(m, kind).reindex(full.index)
        log(f'{sid}: {s.index.min():%Y-%m-%d}..{s.index.max():%Y-%m-%d}, {len(s)} obs')
    early = early0 + list(cols.values())
    G.update(full=full, early=early, cols=cols, raw=raw, monthly=monthly)
    allf = FC.estimate(full, pd.Timestamp('2027-03-31'), shrink=False).factor
    months = pd.date_range(TEST[0], TEST[1], freq='ME')
    cases = [('complete', 0, t) for t in months] + [(m, d, t) for m in METHODS for d in DAYS for t in months]
    log(f'{len(cases)} cases, base early {early0}, daily {list(cols.values())}')
    res = {}
    with ProcessPoolExecutor(max_workers=os.cpu_count() or 2) as ex:
        for case, f, pred, err in ex.map(run_case, cases, chunksize=4):
            if err:
                log('failed', case, err)
            res[case] = (f, pred)
    rows = []
    for m, d in [('complete', 0)] + [(m, d) for d in DAYS for m in METHODS]:
        est = [res[(m, d, t)][0] for t in months]
        pred = [res[(m, d, t)][1] for t in months]
        for tname, tru in (('GDPNow', [truth.get(t, np.nan) for t in months]), ('ours_full', [allf.get(t, np.nan) for t in months])):
            rows.append({'method': m, 'day': d, 'truth': tname, **metrics(est, pred, tru)})
    R = pd.DataFrame(rows)
    R.to_csv(OUT / 'intramonth.csv', index=False)
    log('\n' + R.round(3).to_string(index=False))
    log(f'done in {time.time() - t0:.0f}s')


if __name__ == '__main__':
    main()
