import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location('summary', Path(__file__).resolve().parents[1] / 'scripts' / '15_summary.py')
summary = importlib.util.module_from_spec(spec)
spec.loader.exec_module(summary)


def record(asof, gdp, **extra):
    return {'asof': asof, 'run_started': f'{asof}T23:47:00+00:00', 'quarter': '2026Q4', 'last_actual_quarter': '2026-09-30',
            'code_hash': 'abc', 'nowcast': {'gdp': gdp, 'components': {'CS': {'contribution': gdp}}},
            'gdpnow': {'date': asof, 'gdp': 1.0}, **extra}


class SummaryTest(unittest.TestCase):
    def build(self, rec):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            (out / 'runs').mkdir()
            (out / 'runs' / f'{rec["asof"]}.json').write_text(json.dumps(rec))
            return {m['id']: m for m in summary.build(rec['asof'], out)['measures']}

    def test_fields(self):
        m = self.build(record('2026-12-22', 1.25))
        self.assertEqual(m['gdp_nowcast']['target_period'], '2026Q4')
        self.assertEqual(m['gdp_nowcast']['reference_period'], '2026Q3')
        self.assertEqual(m['gdp_nowcast']['components'], {'CS': 1.25})
        self.assertEqual(m['gdpnow_published']['source'], 'external')
        self.assertNotIn('gdp_nowcast_next', m)

    def test_inputs_id_stable_only_when_estimate_is(self):
        first = self.build(record('2026-12-22', 1.25))['gdp_nowcast']['inputs_id']
        carried = self.build(record('2026-12-23', 1.25, unchanged={'since': '2026-12-22'}))['gdp_nowcast']['inputs_id']
        moved = self.build(record('2026-12-23', 0.45))['gdp_nowcast']['inputs_id']
        self.assertEqual(first, carried)
        self.assertNotEqual(first, moved)

    def test_last_full_year(self):
        levels = {'2024Q4': 100.0, '2025Q4': 102.0, '2026Q3': 104.0}
        year, growth = summary.last_full_year(levels)
        self.assertEqual(year, 2025)
        self.assertAlmostEqual(growth, 2.0)


if __name__ == '__main__':
    unittest.main()
