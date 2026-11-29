"""Diagnostics for a held run: dump what the trade/estimation blocks looked like on the run before and on this one, so a held
day can be understood from the repo alone (a held run commits only status.json otherwise; its database is just a cache).

Writes docs/data/held/<asof>/diag.json (plus copies of the run and decomposition JSON when stages 09/10 got that far).
"""
import json
import shutil

import pandas as pd

from . import store
from .config import ROOT

OUT = ROOT / 'docs' / 'data'
TRADE_PAT = r'(?i)trade|import|export|MM|XM|PTXNET|PTVH|IDS|gold'


def _rows(con, sql, params=()):
    try:
        return con.execute(sql, list(params)).fetchdf().to_dict('records')
    except Exception as e:                                   # a diagnostic must never take the run down
        return [{'error': str(e)}]


def dump(asof, max_runs=3):
    con = store.connect()
    try:
        hist = pd.read_csv(OUT / 'history.csv').sort_values('asof')
        prev = hist[hist['asof'] < asof]
        prev = prev[prev['unchanged'].astype(str).str.lower() != 'true']
        rids = []
        if len(prev):
            rids.append(prev['asof'].iloc[-1])
        have = [r[0] for r in con.execute("SELECT DISTINCT run_id FROM nowcast_components WHERE run_id LIKE 'L3_%' ORDER BY 1").fetchall()]
        rids = [f"L3_{d.replace('-', '')}" for d in rids]
        rids += [r for r in have if r > rids[0] and r not in rids] if rids else have[-max_runs:]   # every estimated run since the last recorded one
        rids = [r for r in rids if r in have][-max_runs - 2:]
        res = dict(asof=asof, runs=rids, all_runs_in_db=have[-12:])
        for rid in rids:
            d = {}
            d['components'] = _rows(con, 'SELECT id, growth_pct, contribution FROM nowcast_components WHERE run_id = ? ORDER BY id', [rid])
            d['aggregates'] = _rows(con, 'SELECT key, value FROM nowcast_aggregates WHERE run_id = ?', [rid])
            d['trade_inv_intermediates'] = _rows(
                con, "SELECT block, key, value FROM nowcast_intermediates WHERE run_id = ? AND (block LIKE 'TRADE%' OR block = 'INV') ORDER BY block, key", [rid])
            d['est_params_non_bridge'] = _rows(con, "SELECT field, k1, k2, value FROM est_params WHERE run_id = ? AND field <> 'bridge' ORDER BY field, k1, k2", [rid])
            res[rid] = d
        schemas = {}
        for t in ('est_frames', 'est_series', 'est_provenance', 'provenance', 'attribution', 'runs', 'raw_pulls', 'fetch_log'):
            if store.table_exists(con, t):
                schemas[t] = [r[0] for r in con.execute(f"SELECT column_name FROM information_schema.columns WHERE table_name = '{t}'").fetchall()]
        res['schemas'] = schemas
        # est_frames / est_series rows that look trade-related, for each run (the BVAR forecasts and monthly levels behind the blend)
        for t in ('est_frames', 'est_series'):
            if t in schemas and 'run_id' in schemas[t]:
                txt = [c for c in schemas[t] if c != 'run_id']
                cond = ' OR '.join(f"regexp_matches(CAST({c} AS VARCHAR), 'trade|import|export|PTXNET|gold', 'i')" for c in txt[:3])
                for rid in rids:
                    res.setdefault(rid, {})[f'{t}_trade'] = _rows(con, f'SELECT * FROM {t} WHERE run_id = ? AND ({cond}) LIMIT 400', [rid])
        # the newest raw pulls of trade series, as first seen on each day: shows whether the October advance level really arrived
        if 'raw_pulls' in schemas:
            res['raw_trade_pulls'] = _rows(con, "SELECT source, series, as_of, COUNT(*) AS n FROM raw_pulls WHERE source ILIKE '%trade%' OR series ILIKE '%trade%' OR source ILIKE '%ids%' OR (source ILIKE '%bea%' AND series ILIKE '%IMP%') GROUP BY 1, 2, 3 ORDER BY as_of DESC LIMIT 80")
    finally:
        con.close()
    out = OUT / 'held' / asof
    out.mkdir(parents=True, exist_ok=True)
    (out / 'diag.json').write_text(json.dumps(res, indent=1, default=str))
    for src in (OUT / 'runs' / f'{asof}.json', OUT / 'decomp' / f'{asof}.json'):
        if src.exists():
            shutil.copy(src, out / ('run.json' if src.parent.name == 'runs' else 'decomp.json'))
    print(f'held diagnostics -> {out / "diag.json"}')
