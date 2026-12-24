import importlib.util
import unittest
from pathlib import Path

import pandas as pd

spec = importlib.util.spec_from_file_location('stage10', Path(__file__).resolve().parents[1] / 'scripts' / '10_decompose.py')
stage10 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stage10)


class PreviousEstimate(unittest.TestCase):
    hist = pd.DataFrame({'asof': ['2026-12-10', '2026-12-22', '2026-12-23', '2026-12-24'], 'quarter': ['2026Q4'] * 4,
                         'unchanged': [False, True, True, False]})

    def test_day_flagged_unchanged_but_estimated(self):
        stored = {'L3_20261223', 'L3_20261224'}
        self.assertEqual(stage10.previous_estimated(self.hist, '2026-12-24', '2026Q4', stored), '2026-12-23')

    def test_nothing_in_store(self):
        self.assertIsNone(stage10.previous_estimated(self.hist, '2026-12-24', '2026Q4', {'L3_20261224'}))


if __name__ == '__main__':
    unittest.main()
