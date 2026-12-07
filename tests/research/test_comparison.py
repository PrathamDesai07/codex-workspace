from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

import pandas as pd

from workbench.cli import main
from workbench.research.comparison import ComparisonSettings, compare
from workbench.data import read_csv
from workbench.engine import Settings
from workbench.experiment import execute
from workbench.storage import export


BARS = b"""date,symbol,open,high,low,close,volume
2025-01-02,ABC,100,100,100,100,1000
2025-01-03,ABC,100,110,100,110,1000
2025-01-06,ABC,110,120,110,120,1000
2025-01-07,ABC,120,120,90,90,1000
2025-01-08,ABC,90,95,90,95,1000
2025-01-09,ABC,95,99,95,99,1000
"""
STRATEGY = "def on_bar(history, params): return params['allocation'], {}"


class MatchedComparisonTest(unittest.TestCase):
    def setUp(self):
        self.dataset = read_csv(BARS, "comparison fixture")
        self.candidate = self.run_experiment("Candidate", 1)
        self.baseline = self.run_experiment("Baseline", 0)

    def run_experiment(self, name, allocation, *, fee=0, holdout=4):
        return execute(name, self.dataset, self.dataset.bars, STRATEGY, {"allocation": allocation},
                       Settings(1000, fee, 0, holdout))

    def test_common_holdout_returns_and_bootstrap(self):
        settings = ComparisonSettings(block_size=2, resamples=100, top_sessions=2)
        report = compare(self.candidate, self.baseline, settings)
        self.assertEqual(report.summary["window"]["first_session"], "2025-01-06")
        self.assertEqual(report.summary["window"]["sessions"], 4)
        self.assertEqual(report.daily["date"].tolist(), list(pd.to_datetime([
            "2025-01-06", "2025-01-07", "2025-01-08", "2025-01-09",
        ])))
        self.assertAlmostEqual(report.daily["return_difference"].iloc[0], 120 / 110 - 1)
        paired = report.summary["paired"]
        self.assertAlmostEqual(paired["cumulative_return_difference"], 99 / 110 - 1)
        self.assertAlmostEqual(paired["daily_difference_sum_excluding_top_sessions"], (90 / 120 - 1) + (99 / 95 - 1))
        self.assertEqual(paired["effective_block_size"], 2)
        self.assertEqual(paired["mean_daily_difference_95pct_interval"],
                         compare(self.candidate, self.baseline, settings).summary["paired"]["mean_daily_difference_95pct_interval"])
        self.assertEqual(report.summary["execution"]["candidate"]["fills"], 0)
        self.assertIsNone(report.summary["execution"]["candidate"]["fixed_fill_extra_break_even_bps"])

    def test_flags_different_assumptions_and_rejects_changed_matched_bars(self):
        baseline = self.run_experiment("Costly baseline", 0, fee=10, holdout=3)
        report = compare(self.candidate, baseline)
        self.assertEqual(report.summary["window"]["sessions"], 3)
        self.assertTrue(any("fee_bps" in warning for warning in report.summary["warnings"]))
        self.assertTrue(any("Holdout starts differ" in warning for warning in report.summary["warnings"]))
        changed = baseline.bars.copy()
        changed.loc[changed.index[-1], "close"] = 98
        with self.assertRaisesRegex(ValueError, "different sessions or market bars"):
            compare(self.candidate, replace(baseline, bars=changed))

    def test_cost_diagnostics_and_actual_fee_stress(self):
        settings = ComparisonSettings(window="full", resamples=100, extra_fee_bps=100)
        candidate = self.run_experiment("Candidate with fees", 1, fee=100)
        report = compare(candidate, self.baseline, settings).summary
        metrics = report["execution"]["candidate"]
        self.assertEqual(metrics["fills"], 1)
        self.assertAlmostEqual(metrics["fees"], 1000 / 101)
        self.assertAlmostEqual(metrics["net_return"], 99 / 101 - 1)
        self.assertAlmostEqual(metrics["pnl_before_recorded_costs"], metrics["net_pnl"] + metrics["fees"])
        self.assertEqual(metrics["fixed_fill_extra_break_even_bps"], 0)
        stressed = report["fee_stress"]["execution"]["candidate"]
        self.assertAlmostEqual(stressed["filled_notional"], 1000 * 100 / 102)
        self.assertAlmostEqual(stressed["net_return"], 99 / 102 - 1)

        short_baseline = execute("Short baseline", self.dataset, self.dataset.bars.iloc[:3],
                                 STRATEGY, {"allocation": 0}, Settings(1000, 100, 0, 1))
        positive = compare(candidate, short_baseline, ComparisonSettings(window="full")).summary
        self.assertAlmostEqual(positive["execution"]["candidate"]["fixed_fill_extra_break_even_bps"], 1900)

    def test_cli_compares_saved_results_without_running_strategy_code(self):
        with TemporaryDirectory() as folder:
            directory = Path(folder)
            paths = [directory / name for name in ("candidate.zip", "baseline.zip", "report.zip")]
            paths[0].write_bytes(export(replace(self.candidate, code="raise ValueError('do not run')")))
            paths[1].write_bytes(export(self.baseline))
            messages = StringIO()
            with redirect_stdout(messages):
                status = main(["compare", str(paths[0]), str(paths[1]), "--seed", "7", "--out", str(paths[2])])
            self.assertEqual(status, 0)
            with ZipFile(paths[2]) as bundle:
                manifest = json.loads(bundle.read("comparison.json"))
                self.assertIn(b"cumulative_return_difference", bundle.read("daily.csv"))
            self.assertEqual(manifest["inputs"]["candidate"]["run_id"], self.candidate.id)
            self.assertEqual(manifest["inputs"]["baseline"]["run_id"], self.baseline.id)
            self.assertEqual(manifest["settings"]["seed"], 7)
            self.assertEqual(manifest, {key: value for key, value in json.loads(messages.getvalue()).items()
                                        if key != "bundle"})
