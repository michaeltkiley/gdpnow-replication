"""Guards for three fixes of 2026-12-02 (IMPLEMENTATION.md DD1, MD8):

1. scripts/09_record.py restate_benchmarks: an earlier record's GDPNow benchmark is replaced only by an update dated BEFORE the
   record's as-of date. The 2026-12-01 run started before that day's releases; GDPNow's same-day update (with them) would have shown a
   -1.68 gap instead of -0.46.
2. gdpnow/factor.py: the factor's AR fit leaves out the months in spec factor.ar_exclude (2020). The COVID swings pulled the AR(1)
   term from about 0.44 to 0.19.
3. gdpnow/public_monthly.py regional_surveys: ISM-style composites (the equal-weighted average of five component indexes), as
   Haver's BOISM and the ISM PMI are built. The headline general-activity index used before tracked BOISM at 0.84 and fell in
   November 2026 while BOISM and the ISM rose or held.
All offline, on made-up data.
"""
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gdpnow import factor as FC, public_monthly as PM  # noqa: E402


def _record_module():
    spec = importlib.util.spec_from_file_location('record09', ROOT / 'scripts' / '09_record.py')
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class RestateBenchmarks(unittest.TestCase):
    def setUp(self):
        self.m = _record_module()
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name)
        (self.out / 'runs').mkdir()
        self.m.OUT = self.out
        # GDPNow updates for 2026Q4: Nov 25 (2.90), Nov 27 (1.89), Dec 1 (3.10)
        pub = []
        for d, g in (('2026-11-25', 2.90), ('2026-11-27', 1.89), ('2026-12-01', 3.10)):
            pub.append(('2026Q4', d, 'growth', 'GDP', g))
            pub.append(('2026Q4', d, 'growth', 'MM', 10 * g))
            pub.append(('2026Q4', d, 'contribution', 'V', g / 10))
        self.con = duckdb.connect()
        self.con.register('p', pd.DataFrame(pub, columns=['quarter', 'date', 'kind', 'key', 'value']))
        self.con.execute('CREATE TABLE gdpnow_published AS SELECT quarter, CAST(date AS DATE) AS date, kind, key, value FROM p')
        # Records written while the workbook still ended on Nov 25
        rows = [(a, n) for a, n in (('2026-11-25', 2.79), ('2026-11-27', 1.42), ('2026-11-29', 1.42), ('2026-12-01', 1.42))]
        self.hist = pd.DataFrame({'asof': [a for a, _ in rows], 'quarter': '2026Q4', 'nowcast': [n for _, n in rows],
                                  'gdpnow_date': '2026-11-25', 'gdpnow': 2.90, 'diff': [n - 2.90 for _, n in rows],
                                  'l1_minus_gdpnow': 1e-7, 'unchanged': False})
        self.hist.to_csv(self.out / 'history.csv', index=False)
        for a, _ in rows:
            (self.out / 'runs' / f'{a}.json').write_text(json.dumps({'asof': a, 'gdpnow': {'date': '2026-11-25', 'gdp': 2.90}}))

    def tearDown(self):
        self.tmp.cleanup()

    def test_only_updates_dated_before_the_record(self):
        self.m.restate_benchmarks(self.con)
        h = pd.read_csv(self.out / 'history.csv').set_index('asof')
        # Nov 25 and Nov 27: no update dated before them beyond Nov 25 (the Nov 27 one is same-day for the Nov 27 record)
        self.assertEqual(h.loc['2026-11-25', 'gdpnow_date'], '2026-11-25')
        self.assertEqual(h.loc['2026-11-27', 'gdpnow_date'], '2026-11-25')
        # Nov 29 and Dec 1: the Nov 27 update, never Dec 1's (same-day, posted with that day's releases)
        for a in ('2026-11-29', '2026-12-01'):
            self.assertEqual(h.loc[a, 'gdpnow_date'], '2026-11-27')
            self.assertAlmostEqual(h.loc[a, 'gdpnow'], 1.89)
            self.assertAlmostEqual(h.loc[a, 'diff'], 1.42 - 1.89)
            self.assertAlmostEqual(h.loc[a, 'gd_MM'], 18.9)
            self.assertAlmostEqual(h.loc[a, 'cd_V'], 0.189)
            self.assertEqual(json.loads((self.out / 'runs' / f'{a}.json').read_text())['gdpnow']['date'], '2026-11-27')

    def test_nowcast_and_integrity_kept(self):
        self.m.restate_benchmarks(self.con)
        h = pd.read_csv(self.out / 'history.csv')
        np.testing.assert_allclose(h.nowcast, self.hist.nowcast)
        np.testing.assert_allclose(h.l1_minus_gdpnow, self.hist.l1_minus_gdpnow)

    def test_idempotent(self):
        self.m.restate_benchmarks(self.con)
        first = (self.out / 'history.csv').read_text()
        self.m.restate_benchmarks(self.con)
        self.assertEqual((self.out / 'history.csv').read_text(), first)


class FactorArWithout2020(unittest.TestCase):
    @staticmethod
    def panel(shock):
        """12 series loading on an AR(1) factor (rho 0.6), 1995-2026, with a common shock in April 2020 of size `shock`."""
        rng = np.random.default_rng(0)
        idx = pd.date_range('1995-01-31', '2026-10-31', freq='ME')
        f = np.zeros(len(idx))
        for t in range(1, len(idx)):
            f[t] = 0.6 * f[t - 1] + rng.normal()
        f[idx.get_loc(pd.Timestamp('2020-04-30'))] += shock
        load = rng.uniform(0.5, 1.5, 12)
        return pd.DataFrame(np.outer(f, load) + rng.normal(scale=0.7, size=(len(idx), 12)), index=idx,
                            columns=[f's{i}' for i in range(12)])

    def rho(self, shock, exclude):
        with mock.patch.object(FC, 'AR_EXCLUDE', exclude):
            return FC.estimate(self.panel(shock), pd.Timestamp('2026-12-31'), shrink=False).rho

    def test_spec_excludes_2020(self):
        self.assertEqual(FC.AR_EXCLUDE, (pd.Timestamp('2020-01-31'), pd.Timestamp('2020-12-31')))

    def test_outlier_in_2020_does_not_move_the_ar(self):
        y2020 = FC.AR_EXCLUDE
        none = (pd.Timestamp('1800-01-31'), pd.Timestamp('1800-01-31'))
        # Without the exclusion a -25 sd shock drags the AR(1) term far from 0.6; with it, the fit barely moves.
        self.assertGreater(abs(self.rho(-25, none)[0] - self.rho(0, none)[0]), 0.15)
        self.assertLess(abs(self.rho(-25, y2020)[0] - self.rho(0, y2020)[0]), 0.05)
        self.assertAlmostEqual(self.rho(-25, y2020).sum(), 0.6, delta=0.1)


class IsmStyleComposites(unittest.TestCase):
    IDS = {'ph': ['NOCDFSA066MSFRBPHI', 'SHCDFSA066MSFRBPHI', 'NECDFSA066MSFRBPHI', 'DTCDFSA066MSFRBPHI', 'IVCDFSA066MSFRBPHI'],
           'ny': ['NOCDISA066MSFRBNY', 'SHCDISA066MSFRBNY', 'NECDISA066MSFRBNY', 'DTCDISA066MSFRBNY', 'IVCDISA066MSFRBNY'],
           'da': ['VNWOSAMFRBDAL', 'PRODSAMFRBDAL', 'NEMPSAMFRBDAL', 'DTMSAMFRBDAL', 'FGISAMFRBDAL']}

    def setUp(self):
        idx = pd.date_range('2026-09-30', '2026-11-30', freq='ME')
        # Philadelphia November 2026 (bos_dif.csv): new orders -0.4, shipments 25.7, employment 11.6, delivery 3.5, inventories 5.3;
        # headline general activity 6.3, down from 20.9.
        data = {i: pd.Series([10.0, 10.0, v], index=idx) for i, v in zip(self.IDS['ph'], [-0.4, 25.7, 11.6, 3.5, 5.3])}
        data.update({i: pd.Series([2.0, 4.0, 6.0], index=idx) for i in self.IDS['ny']})
        data.update({i: pd.Series([1.0, 1.0, 1.0], index=idx) for i in self.IDS['da']})
        data['NEMPSAMFRBDAL'] = pd.Series([1.0, np.nan, 1.0], index=idx)            # Dallas employment missing in October
        data['GACDFSA066MSFRBPHI'] = pd.Series([37.8, 20.9, 6.3], index=idx)
        data.update({i: pd.Series([40.0, 40.0, 40.0], index=idx) for i in ('PPCDFSA066MSFRBPHI', 'PPCDISA066MSFRBNY', 'PRMSAMFRBDAL')})
        self.cx = mock.Mock()
        self.cx.fred_opt = lambda i: data.get(i)
        self.reg = PM.regional_surveys(self.cx)
        self.idx = idx

    def test_philly_is_the_five_component_average(self):
        self.assertAlmostEqual(self.reg['philly_ism'][self.idx[-1]], np.mean([-0.4, 25.7, 11.6, 3.5, 5.3]))
        self.assertAlmostEqual(50 + self.reg['philly_ism'][self.idx[-1]] / 2, 54.57)      # BOISM: workbook 53.7, headline stand-in 53.2

    def test_composite_averages_districts_and_drops_incomplete_ones(self):
        c = self.reg['composite']
        self.assertAlmostEqual(c[self.idx[0]], np.mean([10.0, 2.0, 1.0]))
        self.assertAlmostEqual(c[self.idx[1]], np.mean([10.0, 4.0]))                     # Dallas has 4 of 5 in October: left out
        self.assertAlmostEqual(c[self.idx[2]], np.mean([np.mean([-0.4, 25.7, 11.6, 3.5, 5.3]), 6.0, 1.0]))

    def test_headline_index_not_used(self):
        self.assertNotAlmostEqual(self.reg['philly_ism'][self.idx[-1]], 6.3)


if __name__ == '__main__':
    unittest.main()
