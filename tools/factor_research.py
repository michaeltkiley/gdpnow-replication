"""Research: which public series improve the dynamic factor at the ragged edge (the newest month, when only early series report)?

Run in CI after stage 02 for ASOF (needs data/<asof>_public_inputs.pkl and the workbook in the store). Writes out/ (log, tables).

1. Candidates: every SA monthly diffusion index in the FRED releases of the regional Fed surveys (discovered from seed series and
   searches), the Richmond Fed manufacturing and services surveys (bank website), the Kansas City Fed surveys (bank website, if
   reachable), and hand-picked financial, claims, consumer and payroll series.
2. Screening: target = the innovation of GDPNow's factor (workbook) relative to its own AR(3) prediction. Base model = the series
   that report the newest month in today's production panel. Each candidate is scored by what it adds (its month-t and t-1 values),
   then forward selection by BIC on 2005-2019; out-of-sample RMSE on 2021-07..2026-10.
3. Verification with the production factor model (gdpnow/factor.py): for each test month t, the panel through t-1 plus month t from
   the early series only; factor re-estimated each month; compared with GDPNow's factor.
4. Today's (ASOF) newest-month factor with each panel.
"""
import io
import json
import re
import sys
import time
import urllib.parse
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
warnings.filterwarnings('ignore')
from gdpnow import factor as FC, inputs, public_data as P, store  # noqa: E402

ASOF = sys.argv[1] if len(sys.argv) > 1 else '2026-12-02'
OUT = ROOT / 'out'
OUT.mkdir(exist_ok=True)
LOG = open(OUT / 'log.txt', 'w')
TRAIN = ('2005-01-31', '2019-12-31')
TEST = ('2021-07-31', '2026-10-31')
MONTH0 = pd.Timestamp(ASOF).to_period('M').to_timestamp()          # first day of the as-of month: later days are incomplete


def log(*a):
    s = ' '.join(str(x) for x in a)
    print(s, flush=True)
    LOG.write(s + '\n')
    LOG.flush()


def fred_json(path, **q):
    q.update(api_key=__import__('os').environ['FRED_API_KEY'], file_type='json')
    return P._get(P.FRED + path + '?' + urllib.parse.urlencode(q))


def monthly(s):
    """Month-end monthly series; daily/weekly data averaged over complete months only."""
    s = s.dropna()
    if len(s) < 3:
        return s
    if np.median(np.diff(s.index.values).astype('timedelta64[D]').astype(int)) < 25:
        s = s[s.index < MONTH0]
        return s.resample('ME').mean()
    s.index = s.index.to_period('M').to_timestamp(how='end').normalize()
    return s[~s.index.duplicated(keep='last')]


def tf(s, kind):
    return s if kind == 'lev' else (s.diff() if kind == 'd' else 1200 * np.log(s / s.shift(1)))


# ------------------------------------------------------------------------------------------------------------- candidates
HAND = [  # (FRED id, transform, note)
    ('DGS2', 'd', '2y Treasury'), ('DGS5', 'd', '5y Treasury'), ('DGS10', 'd', '10y Treasury'),
    ('T10Y3M', 'lev', 'term spread'), ('T10Y3M', 'd', 'term spread'), ('BAA10Y', 'lev', 'Baa spread'), ('BAA10Y', 'd', 'Baa spread'),
    ('AAA10Y', 'd', 'Aaa spread'), ('NASDAQCOM', 'dl', 'Nasdaq'), ('SP500', 'dl', 'S&P 500 (10y only)'), ('VIXCLS', 'lev', 'VIX'),
    ('VIXCLS', 'd', 'VIX'), ('NFCI', 'lev', 'Chicago Fed NFCI'), ('NFCI', 'd', 'Chicago Fed NFCI'), ('ANFCI', 'lev', 'adjusted NFCI'),
    ('ANFCI', 'd', 'adjusted NFCI'), ('STLFSI4', 'lev', 'St. Louis stress'), ('DTWEXBGS', 'dl', 'broad dollar'),
    ('DCOILWTICO', 'dl', 'WTI'), ('GASREGW', 'dl', 'gasoline'), ('MORTGAGE30US', 'd', '30y mortgage'), ('TOTLL', 'dl', 'bank loans H.8'),
    ('CCSA', 'dl', 'continuing claims'), ('UMCSENT', 'lev', 'Michigan sentiment level'), ('ADPMNUSNERSA', 'dl', 'ADP payrolls (late)'),
    ('USEPUINDXD', 'lev', 'Baker-Bloom-Davis policy uncertainty (daily)'), ('USEPUINDXD', 'd', 'Baker-Bloom-Davis policy uncertainty (daily)'),
    ('USEPUINDXM', 'lev', 'Baker-Bloom-Davis policy uncertainty (monthly)'), ('WLEMUINDXD', 'lev', 'Baker-Bloom-Davis equity market uncertainty'),
    ('WLEMUINDXD', 'd', 'Baker-Bloom-Davis equity market uncertainty'), ('WEI', 'lev', 'Weekly Economic Index (Lewis-Mertens-Stock)'),
]
NEWS_URL = 'https://www.frbsf.org/wp-content/uploads/news_sentiment_data.xlsx'      # SF Fed Daily News Sentiment (Shapiro-Sudhof-Wilson)
MICH_URL = 'https://www.sca.isr.umich.edu/files/tbmiccice.csv'                      # Michigan current conditions (ICC) and expectations (ICE)
LATE = {'ADPMNUSNERSA'}          # published after the first business day of the next month: not an early series
IN_PANEL = {'GACDFSA066MSFRBPHI', 'GAFDFSA066MSFRBPHI', 'GACDISA066MSFRBNY', 'BACTSAMFRBDAL'}
SEEDS = ['GACDFSA066MSFRBPHI', 'GACDISA066MSFRBNY', 'BACTSAMFRBDAL']
SEARCHES = ['Nonmanufacturing Business Outlook Survey', 'Business Leaders Survey', 'Texas Service Sector Outlook Survey',
            'Texas Retail Outlook Survey', 'Kansas City Manufacturing Survey', 'Richmond Fifth District manufacturing',
            'Tenth District Manufacturing']
RICHMOND = {'RMFG': 'https://www.richmondfed.org/-/media/RichmondFedOrg/region_communities/regional_data_analysis/regional_economy/'
                    'surveys_of_business_conditions/manufacturing/data/mfg_historicaldata.xlsx',
            'RSVC': 'https://www.richmondfed.org/-/media/RichmondFedOrg/region_communities/regional_data_analysis/regional_economy/'
                    'surveys_of_business_conditions/non-manufacturing/data/nmf_historicaldata.xlsx'}
KC_PAGES = []      # the Kansas City Fed site times out from GitHub runners and from here (tried 2026-12-02)


def discover_fred():
    rel = {}
    for sid in SEEDS:
        try:
            r = fred_json('series/release', series_id=sid)['releases'][0]
            rel[r['id']] = r['name']
        except Exception as e:
            log('seed failed', sid, e)
    for text in SEARCHES:
        try:
            hits = fred_json('series/search', search_text=text, limit=5)['seriess']
        except Exception as e:
            log('search failed', text, e)
            continue
        for h in hits[:3]:
            try:
                r = fred_json('series/release', series_id=h['id'])['releases'][0]
                if 'survey' in r['name'].lower():           # a search can land on a non-survey release (Employment Situation)
                    rel.setdefault(r['id'], r['name'])
            except Exception:
                pass
    log('FRED releases searched:', json.dumps(rel))
    out = {}
    for rid, name in rel.items():
        n = 0
        for off in range(0, 3000, 1000):
            ss = fred_json('release/series', release_id=rid, limit=1000, offset=off).get('seriess', [])
            for s in ss:
                t = s['title']
                if (s['frequency_short'] == 'M' and s.get('seasonal_adjustment_short') == 'SA' and s['observation_start'] <= '2008-12-31'
                        and s['observation_end'] >= '2026-09-01' and 'percent' not in t.lower() and s['id'] not in IN_PANEL):
                    out[s['id']] = (t, name)
                    n += 1
            if len(ss) < 1000:
                break
        log(f'  release {rid} {name}: {n} candidate series')
    return out


def excel_candidates(prefix, content):
    """All numeric columns of every sheet with a date column (first column parseable as dates for >= 100 rows)."""
    out = {}
    x = pd.ExcelFile(io.BytesIO(content))
    for sh in x.sheet_names:
        d = pd.read_excel(x, sh, header=None)
        log(f'  {prefix} sheet {sh!r} shape {d.shape}; first rows:\n' + d.head(6).iloc[:, :8].to_string())
        hdr = None
        for i in range(min(15, len(d))):
            if pd.to_datetime(d.iloc[i + 1:i + 30, 0], errors='coerce').notna().mean() > 0.8:
                hdr = i
                break
        if hdr is None:
            continue
        dates = pd.to_datetime(d.iloc[hdr + 1:, 0], errors='coerce')
        for j in range(1, d.shape[1]):
            v = pd.to_numeric(d.iloc[hdr + 1:, j], errors='coerce')
            s = pd.Series(v.values, index=dates.values).dropna()
            s = s[s.index.notna()]
            if len(s) >= 100:
                name = f'{prefix}_{sh}_{d.iloc[hdr, j]}'.replace(' ', '_')[:60]
                out[name] = monthly(s.sort_index())
    return out


def load_candidates():
    X, meta = {}, {}
    for sid, kind, note in HAND:
        try:
            s = monthly(P._alfred_get(sid, ASOF))
            X[f'{sid}:{kind}'] = tf(s, kind)
            meta[f'{sid}:{kind}'] = note
        except Exception as e:
            log('hand-picked failed', sid, e)
    for sid, (title, rel) in discover_fred().items():
        try:
            X[f'{sid}:lev'] = monthly(P._alfred_get(sid, ASOF))
            meta[f'{sid}:lev'] = f'{rel}: {title}'
        except Exception as e:
            log('fred failed', sid, e)
    for k, url in RICHMOND.items():
        try:
            d = pd.read_excel(io.BytesIO(P.get_bytes(url)))
            d = d.set_index(pd.to_datetime(d.iloc[:, 0]))
            for c in d.columns:
                if str(c).startswith('sa_'):
                    X[f'{k}_{c}:lev'] = monthly(pd.to_numeric(d[c], errors='coerce'))
                    meta[f'{k}_{c}:lev'] = f'Richmond Fed {k}: {c}'
            log(f'Richmond {k}: {d.index.min():%Y-%m}..{d.index.max():%Y-%m}')
        except Exception as e:
            log('Richmond failed', k, e)
    try:
        d = pd.read_excel(io.BytesIO(P.get_bytes(NEWS_URL)), sheet_name='Data')
        news = monthly(pd.Series(d.iloc[:, 1].to_numpy(), index=pd.to_datetime(d.iloc[:, 0])).astype(float))
        for kind in ('lev', 'd'):
            X[f'NEWS:{kind}'] = tf(news, kind)
            meta[f'NEWS:{kind}'] = 'SF Fed Daily News Sentiment'
        log(f'news sentiment through {d.iloc[:, 0].max()}')
    except Exception as e:
        log('news sentiment failed', e)
    try:
        d = pd.read_csv(io.BytesIO(P.get_bytes(MICH_URL)))
        d.index = pd.to_datetime(d.Month.str.strip() + ' ' + d.YYYY.astype(str), format='%B %Y') + pd.offsets.MonthEnd(0)
        for c in ('ICC', 'ICE'):
            v = pd.to_numeric(d[c], errors='coerce').loc['1978-01-01':]                # monthly from 1978 (quarterly before)
            for kind in ('lev', 'd'):
                X[f'MICH_{c}:{kind}'] = tf(v, kind)
                meta[f'MICH_{c}:{kind}'] = f'Michigan {"current conditions" if c == "ICC" else "expectations"}'
    except Exception as e:
        log('Michigan components failed', e)
    for page in KC_PAGES:
        try:
            html = P.get_bytes(page).decode('utf-8', 'ignore')
            links = sorted(set(re.findall(r'href="([^"]+\.(?:xlsx|xls|csv)[^"]*)"', html, re.I)))
            log('KC', page, 'data links:', links)
            for l in links:
                url = urllib.parse.urljoin(page, l)
                if 'histor' not in url.lower():
                    continue
                for name, s in excel_candidates('KC', P.get_bytes(url)).items():
                    X[name + ':lev'] = s
                    meta[name + ':lev'] = f'Kansas City Fed: {url.rsplit("/", 1)[-1]}'
        except Exception as e:
            log('KC failed', page, e)
    return X, meta


# --------------------------------------------------------------------------------------------------------------- screening
def ols(y, X):
    b, *_ = np.linalg.lstsq(X, y, rcond=None)
    return b, y - X @ b


def design(cols, frame, idx):
    parts = [np.ones(len(idx))]
    for c in cols:
        z = frame[c]
        parts += [z.reindex(idx).to_numpy(), z.shift(1).reindex(idx).to_numpy()]
    return np.column_stack(parts)


def fit_eval(cols, frame, y, same_as=None):
    """Train BIC, test RMSE, train R2 and sample sizes of y ~ (month t, t-1 values of cols). With `same_as` (a longer column
    list), the sample is restricted to the months where those columns exist, so models on different series compare on the same months."""
    tr = y.loc[TRAIN[0]:TRAIN[1]].index
    te = y.loc[TEST[0]:TEST[1]].index
    Xtr, Xte = design(cols, frame, tr), design(cols, frame, te)
    ok = ~np.isnan(Xtr).any(axis=1)
    okt = ~np.isnan(Xte).any(axis=1)
    if same_as is not None:
        ok &= ~np.isnan(design(same_as, frame, tr)).any(axis=1)
        okt &= ~np.isnan(design(same_as, frame, te)).any(axis=1)
    b, e = ols(y[tr].to_numpy()[ok], Xtr[ok])
    n, k = ok.sum(), Xtr.shape[1]
    bic = n * np.log((e ** 2).mean()) + k * np.log(n)
    rmse = float(np.sqrt(((y[te].to_numpy()[okt] - Xte[okt] @ b) ** 2).mean())) if okt.any() else np.nan
    yt = y[tr].to_numpy()[ok]
    r2 = 1 - (e ** 2).sum() / ((yt - yt.mean()) ** 2).sum()
    return bic, rmse, r2, int(n), int(okt.sum())


def main():
    t0 = time.time()
    import pickle
    con = store.connect()
    d = pickle.load(open(ROOT / 'data' / f'{ASOF.replace("-", "")}_public_inputs.pkl', 'rb'))
    inp, panel0, _, _ = d['bundle']
    last = panel0.dropna(how='all').index.max()
    early0 = list(panel0.loc[last].dropna().index)
    log(f'production panel {panel0.shape}, newest month {last:%Y-%m} reported by {len(early0)}: {early0}')
    truth = inputs.from_workbook(con, store.latest_vintage(con)).factor
    log('GDPNow factor, last months:', truth.loc['2026-08':].round(3).to_dict())
    tr = truth.loc[:'2026-10-31']
    F = np.column_stack([tr.shift(k) for k in (1, 2, 3)])
    ok = ~np.isnan(F).any(axis=1)
    rho, _ = ols(tr.to_numpy()[ok], F[ok])
    y = (tr - pd.Series(F @ rho, index=tr.index)).dropna()
    log('GDPNow factor AR(3):', rho.round(3), 'innovation sd', round(y.std(), 3))

    X, meta = load_candidates()
    log(f'{len(X)} candidates loaded ({time.time() - t0:.0f}s)')
    frame = {}
    for c in early0:
        s = panel0[c]
        frame[c] = (s - s.mean()) / s.std()
    for c, s in X.items():
        s = s.replace([np.inf, -np.inf], np.nan).dropna()
        if len(s) < 60 or s.std() == 0:
            continue
        frame[c] = (s - s.mean()) / s.std()
    frame = pd.DataFrame(frame).reindex(pd.date_range('1960-01-31', '2026-12-31', freq='ME'))
    cands = [c for c in frame.columns if c not in early0]
    nov_ok = [c for c in cands if pd.notna(frame.loc[last, c])]
    log(f'{len(cands)} usable candidates; {len(nov_ok)} report {last:%Y-%m} by {ASOF}')

    base = fit_eval(early0, frame, y)
    ar_rmse = float(np.sqrt((y.loc[TEST[0]:TEST[1]] ** 2).mean()))
    log(f'\nAR-only test RMSE {ar_rmse:.3f}; base (production early series) BIC {base[0]:.1f} test RMSE {base[1]:.3f} train R2 {base[2]:.3f} n={base[3]}/{base[4]}')
    rows = []
    for c in cands:
        r = fit_eval(early0 + [c], frame, y)
        b0 = fit_eval(early0, frame, y, same_as=early0 + [c])           # base model on the candidate's own months
        rows.append((c, meta.get(c, ''), c.split(':')[0] in LATE, pd.notna(frame.loc[last, c]), r[0] - b0[0], r[1] - b0[1], r[2] - b0[2], r[3], r[4]))
    S = pd.DataFrame(rows, columns=['cand', 'what', 'late', f'has_{last:%Y%m}', 'dBIC', 'dRMSE_test', 'dR2_train', 'n_train', 'n_test'])
    S = S.sort_values('dBIC')
    S.to_csv(OUT / 'screen.csv', index=False)
    log('\nTop 40 single additions (negative dBIC = better):\n' + S.head(40).round(3).to_string(index=False))
    log('\nBy group (best dBIC):\n' + S.assign(g=S.what.str.split(':').str[0]).groupby('g').dBIC.min().sort_values().round(1).to_string())

    pool = [c for c in S.cand if not any(c.startswith(l) for l in LATE) and S.set_index('cand').n_train[c] >= 150
            and pd.notna(frame.loc[last, c])]
    sel, cur = [], base
    steps = []
    for _ in range(20):
        best = None
        for c in pool:
            if c in sel:
                continue
            r = fit_eval(early0 + sel + [c], frame, y)
            if r[3] < 150:
                continue
            gain = r[0] - fit_eval(early0 + sel, frame, y, same_as=early0 + sel + [c])[0]     # same months
            if best is None or gain < best[2]:
                best = (c, r, gain)
        if best is None or best[2] > -2:
            break
        sel.append(best[0])
        cur = best[1]
        steps.append((best[0], meta.get(best[0], ''), cur[0], cur[1], cur[2]))
        log(f'  + {best[0]:40s} BIC {cur[0]:8.1f} test RMSE {cur[1]:.3f} R2 {cur[2]:.3f}  {meta.get(best[0], "")}')
    json.dump({'early0': early0, 'selected': sel, 'meta': {c: meta.get(c, '') for c in sel}}, open(OUT / 'selected.json', 'w'), indent=1)

    # ----------------------------------------------------------------------------------------------- factor-model verification
    def panel_with(extra):
        p = panel0.copy()
        for c in extra:
            p[c] = X[c].reindex(p.index)
        return p
    broad = [c for c in S[(S.dBIC < -6) & ~S.late].cand if c in pool][:40]
    sets = {'production': [], 'selected': sel, 'broad': broad}
    json.dump({'early0': early0, 'selected': sel, 'broad': broad}, open(OUT / 'selected.json', 'w'), indent=1)
    log(f'\nbroad set ({len(broad)}): {broad}')
    test_months = pd.date_range(TEST[0], TEST[1], freq='ME')
    res = {}
    for name, extra in sets.items():
        p = panel_with(extra)
        early = early0 + extra
        est, pred, tru = [], [], []
        t1 = time.time()
        for t in test_months:
            q = p.loc[:t].copy()
            q.loc[t, [c for c in q.columns if c not in early]] = np.nan
            try:
                r = FC.estimate(q, t, shrink=False)
            except Exception as e:
                log('estimate failed', name, t, e)
                continue
            f = r.factor
            est.append(f[t])
            pred.append(float(np.dot(r.rho, f.loc[:t].iloc[[-2, -3, -4]].to_numpy())))
            tru.append(truth.get(t, np.nan))
        est, pred, tru = map(np.array, (est, pred, tru))
        x, yy = est - pred, tru - pred
        slope = float((x * yy).sum() / (x * x).sum())
        w = float(np.clip(slope, 0, 1))
        res[name] = {'rmse_pred_only': float(np.sqrt(((pred - tru) ** 2).mean())), 'rmse_unshrunk': float(np.sqrt(((est - tru) ** 2).mean())),
                     'rmse_shrunk_opt': float(np.sqrt(((pred + w * x - tru) ** 2).mean())), 'slope': slope,
                     'corr_innov': float(np.corrcoef(x, yy)[0, 1]), 'n': int(len(est)), 'seconds': round(time.time() - t1)}
        full = FC.estimate(p, pd.Timestamp('2027-03-31'), shrink=False)
        j = pd.concat([full.factor, truth], axis=1, keys=['o', 'g']).loc[:'2026-10-31'].dropna()
        res[name]['corr_full_sample'] = float(j.o.corr(j.g))
        res[name]['nov_unshrunk'] = float(full.factor[last])
        sh = FC.estimate(p, pd.Timestamp('2027-03-31'), shrink=True)
        res[name]['nov_shrunk'] = float(sh.factor[last])
        res[name]['edge_weight'] = sh.edge_weight
        log(f'{name}: ' + json.dumps({k: round(v, 3) if isinstance(v, float) else v for k, v in res[name].items()}))
    res['gdpnow_nov'] = float(truth.get(last, np.nan))
    json.dump(res, open(OUT / 'verify.json', 'w'), indent=1)
    log(f'\nGDPNow {last:%Y-%m} factor {res["gdpnow_nov"]:.3f}. Done in {time.time() - t0:.0f}s')


if __name__ == '__main__':
    main()
