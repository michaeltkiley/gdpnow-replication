"""Stage 15: write docs/data/summary.json, the small machine-readable record of the day's headline numbers that the website
collects across trackers (current quarter: replication and published GDPNow; next quarter when the chained run exists).

Reads only the records stage 09 wrote; estimates nothing. Past values are kept by git history of the file.

Fields per measure: reference_period is the last quarter of GDP that BEA has published, target_period the quarter nowcast,
data_through the data date, inputs_id a fingerprint that stays the same when nothing about the estimate changed
(so "no new data" can be told apart from a re-estimate that rounds to no change).

Usage: python scripts/15_summary.py --asof YYYY-MM-DD
"""
import argparse
import hashlib
import json
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / 'docs' / 'data'


def fingerprint(*parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:16]


def quarter_of(date):
    """'2026-09-30' -> '2026Q3'."""
    return f'{date[:4]}Q{(int(date[5:7]) - 1) // 3 + 1}'


def contributions(components):
    return {k: v['contribution'] for k, v in components.items()}


def build(asof, out=OUT):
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
    return {'schema': 1, 'tracker': 'gdpnow-replication', 'run_time': rec.get('run_started'), 'status': 'ok',
            'code_version': rec.get('code_hash'), 'measures': measures}


def write(asof, out=OUT):
    path = out / 'summary.json'
    path.write_text(json.dumps(build(asof, out), indent=1, allow_nan=False) + '\n')
    return path


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--asof', required=True)
    print(f'wrote {write(ap.parse_args().asof)}')


if __name__ == '__main__':
    main()
