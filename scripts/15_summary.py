"""Stage 15: write docs/data/summary.json, the small machine-readable record of the day's headline numbers that the website
collects across trackers (current quarter: replication and published GDPNow; next quarter when the chained run exists).

Reads the records stage 09 wrote and published real GDP from BEA's bulk file (for Q4/Q4); estimates nothing. Past values are kept by git history of the file.

Fields per measure: reference_period is the last quarter of GDP that BEA has published, target_period the quarter nowcast,
data_through the data date, inputs_id a fingerprint that stays the same when nothing about the estimate changed
(so "no new data" can be told apart from a re-estimate that rounds to no change).

Usage: python scripts/15_summary.py --asof YYYY-MM-DD
"""
import argparse
import hashlib
import json
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / 'docs' / 'data'


def fingerprint(*parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:16]


def quarter_of(date):
    """'2026-09-30' -> '2026Q3'."""
    return f'{date[:4]}Q{(int(date[5:7]) - 1) // 3 + 1}'


def contributions(components):
    return {k: v['contribution'] for k, v in components.items()}


def published_gdp():
    """Published real GDP (chained dollars, quarterly) from BEA's bulk file, table 1.1.6 line 1: {'2026Q3': level}."""
    sys.path.insert(0, str(OUT.parents[1]))
    from gdpnow import bea_bulk
    d = bea_bulk.table('T10106', 'Q')
    d = d[d.series.str.startswith('1|')]
    return {quarter_of(str(t)[:10]): float(v) for t, v in zip(d.date, d.value)}


def q4q4(levels, nowcast, quarter):
    """Q4/Q4 growth for the year of a fourth-quarter nowcast: published Q3 level grown by it, over last year's Q4."""
    year = int(quarter[:4])
    q3, base = levels.get(f'{year}Q3'), levels.get(f'{year - 1}Q4')
    if not quarter.endswith('Q4') or q3 is None or base is None:
        return None
    return 100 * (q3 * (1 + nowcast / 100) ** 0.25 / base - 1)


def last_full_year(levels):
    """(year, Q4/Q4 growth) for the latest year whose fourth quarter BEA has published, or None."""
    for year in sorted({int(q[:4]) for q in levels if q.endswith('Q4')}, reverse=True):
        if f'{year - 1}Q4' in levels:
            return year, 100 * (levels[f'{year}Q4'] / levels[f'{year - 1}Q4'] - 1)
    return None


def build(asof, out=OUT, levels=None):
    rec = json.loads((out / 'runs' / f'{asof}.json').read_text())
    reference = quarter_of(rec['last_actual_quarter'])

    def measure(id, label, value, target, source, data_through, inputs_id, **extra):
        return {'id': id, 'label': label, 'value': value, 'unit': 'percent_saar', 'reference_period': reference,
                'target_period': target, 'data_through': data_through, 'inputs_id': inputs_id, 'source': source,
                'provenance': 'as_published', **extra}

    measures = [measure('gdp_nowcast', 'Real GDP growth, replication', rec['nowcast']['gdp'], rec['quarter'], 'model', asof,
                        fingerprint(rec['nowcast'], rec.get('code_hash')), components=contributions(rec['nowcast']['components']))]
    g = rec.get('gdpnow')
    if g and g.get('gdp') is not None:
        measures.append(measure('gdpnow_published', 'Real GDP growth, Atlanta Fed GDPNow', g['gdp'], rec['quarter'],
                                'external', g['date'], fingerprint(g['date'], g['gdp'])))
    nxt = out / 'next' / 'runs' / f'{asof}.json'
    if nxt.exists():
        n = json.loads(nxt.read_text())
        measures.append(measure('gdp_nowcast_next', 'Real GDP growth, next quarter (experimental)', n['nowcast']['gdp'],
                                n['quarter'], 'model', asof, fingerprint(n['nowcast'], rec.get('code_hash'))))
    if levels:
        before = dict(zip(sorted(levels)[1:], sorted(levels)))
        if reference in levels and reference in before:
            growth = 100 * ((levels[reference] / levels[before[reference]]) ** 4 - 1)
            measures.append(measure('gdp_published', 'Real GDP growth, latest published quarter', growth, reference,
                                    'official', asof, fingerprint(reference, growth)))
        done = last_full_year(levels)
        if done:
            year, growth = done
            entry = measure('gdp_q4q4_published', 'Real GDP growth, Q4/Q4 published', growth, f'{year}Q4', 'official', asof,
                            fingerprint(year, growth))
            measures.append({**entry, 'unit': 'percent_q4q4'})
        year = q4q4(levels, rec['nowcast']['gdp'], rec['quarter'])
        if year is not None:
            entry = measure('gdp_q4q4_nowcast', 'Real GDP growth, Q4/Q4 nowcast', year, rec['quarter'], 'model', asof,
                            fingerprint(rec['nowcast'], levels.get(reference)))
            measures.append({**entry, 'unit': 'percent_q4q4'})
    return {'schema': 1, 'tracker': 'gdpnow-replication', 'run_time': rec.get('run_started'), 'status': 'ok',
            'code_version': rec.get('code_hash'), 'measures': measures}


def write(asof, out=OUT, levels=None):
    path = out / 'summary.json'
    path.write_text(json.dumps(build(asof, out, levels), indent=1, allow_nan=False) + '\n')
    return path


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--asof', required=True)
    asof = ap.parse_args().asof
    try:
        levels = published_gdp()
    except Exception as e:     # the nowcast record is still worth writing
        levels = None
        print(f'published GDP unavailable, Q4/Q4 omitted: {e}')
    print(f'wrote {write(asof, levels=levels)}')


if __name__ == '__main__':
    main()
