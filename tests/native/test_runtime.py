from importlib import import_module
from importlib.machinery import EXTENSION_SUFFIXES
from pathlib import Path
import unittest

import numpy as np
import pandas as pd

from workbench._execution import variance_forecasts


class NativeRuntimeTest(unittest.TestCase):
    def test_all_translation_units_load_as_extensions(self):
        root = Path(__file__).resolve().parents[2]
        for source in sorted((root / "workbench").rglob("*.pyx")):
            name = ".".join(source.relative_to(root).with_suffix("").parts)
            with self.subTest(module=name):
                file = import_module(name).__file__
                self.assertTrue(file.endswith(tuple(EXTENSION_SUFFIXES)), file)

    def test_variance_matches_independent_rolling_and_ewma_references(self):
        squared = np.r_[np.nan, np.random.default_rng(41).normal(0, .01, 80)**2]
        series = pd.Series(squared)
        for lookback, horizon in ((2, 1), (20, 5), (80, 30)):
            trailing = series.rolling(lookback).mean()
            seed = series.iloc[lookback:].copy()
            seed.iloc[0] = trailing.iloc[lookback]
            expected = seed.ewm(alpha=.06, adjust=False).mean().reindex(series.index)
            persistence, ewma = variance_forecasts(squared, lookback, .94, horizon)
            np.testing.assert_allclose(persistence, horizon * trailing, rtol=1e-12, equal_nan=True)
            np.testing.assert_allclose(ewma, horizon * expected, rtol=1e-12, equal_nan=True)
            short = variance_forecasts(squared[:40], lookback, .94, horizon)
            np.testing.assert_array_equal(short[0], persistence[:40])
            np.testing.assert_array_equal(short[1], ewma[:40])
