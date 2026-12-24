"""Stage 10: layer-1 decomposition of today's change in the nowcast versus the previous run of the same quarter,
plus the raw data that changed grouped by data release. Writes docs/data/decomp/<asof>.json.

Usage: python scripts/10_decompose.py --asof YYYY-MM-DD [--prev YYYY-MM-DD] [--force]
"""
import argparse
import json
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gdpnow import decompose, releases, store
from gdpnow.config import ROOT

OUT = ROOT / 'docs' / 'data'


def previous_estimated(hist, asof, quarter, stored):
    """Latest earlier as-of date of the same quarter whose estimates are still in the store, or None. The history's `unchanged`
    flag cannot be used for this: a second run on the same day with no new data carries the day forward and sets it, hiding that
    the day was estimated; the comparison then reached back to a run the store had already dropped."""
    days = hist[(hist['asof'] < asof) & (hist['quarter'] == quarter)]['asof']
    return max((d for d in days if f'L3_{d.replace("-", "")}' in stored), default=None)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--asof', required=True)
    ap.add_argument('--prev', help='previous as-of date (default: latest earlier run of the same quarter)')
    ap.add_argument('--force', action='store_true')
    a = ap.parse_args()
    out = OUT / 'decomp' / f'{a.asof}.json'
    if out.exists() and not a.force:
        print(f'{out.name} exists; use --force to rewrite')
        return
    hist = pd.read_csv(OUT / 'history.csv')
    cur = hist[hist['asof'] == a.asof]
    if cur.empty:
        sys.exit(f'{a.asof} not in history.csv: run stage 09 first')
    q = cur['quarter'].iloc[0]
    con = store.connect()
    stored = {r[0] for r in con.execute('SELECT DISTINCT run_id FROM nowcast_aggregates').fetchall()}
    prev = a.prev or previous_estimated(hist, a.asof, q, stored)
    if not prev:
        print(f'{a.asof}: no earlier estimate of {q} to compare with')
        return
    r0, r1 = decompose.load(con, f'L3_{prev.replace("-", "")}'), decompose.load(con, f'L3_{a.asof.replace("-", "")}')
    res = decompose.component_effects(r0, r1)
    ch = releases.changes(con, prev, a.asof)
    rel = []
    for name, g in ch.groupby('release'):
        rel.append(dict(release=name, series=len(g), new_observations=int(g.n_new.sum()), revised_values=int(g.n_rev.sum()),
                        latest_period=str(g.last_new.max())[:10] if g.last_new.notna().any() else None,
                        examples=sorted(g.series)[:8]))
    rel.sort(key=lambda r: -r['series'])
    rec = dict(asof=a.asof, previous=prev, quarter=q, layer1=res, data_changes=rel)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rec, indent=1, default=float))
    h = res['headline']
    print(f'{prev} -> {a.asof}: {h["from_"]:.3f} -> {h["to"]:.3f} ({h["delta"]:+.3f} pp); {len(rel)} releases with new data; '
          f'top driver: {res["drivers"][0]["component"]} {res["drivers"][0]["what"]} {res["drivers"][0]["pp"]:+.3f}')


if __name__ == '__main__':
    main()
