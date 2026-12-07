from dataclasses import replace
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import pandas as pd

from workbench.cli import main
from workbench.research.comparison import ComparisonSettings, compare
from workbench.data import read_csv
from workbench.engine import Settings, run_backtest
from workbench.experiment import execute, replay
from workbench.research.scenarios import export_scenarios, run_scenarios
from workbench.storage import export
from workbench.strategy import evaluate_signals


BARS = b"""date,symbol,open,high,low,close,volume
2025-01-02,X,100,100,100,100,20
2025-01-03,X,95,95,95,95,100
2025-01-06,X,110,110,110,110,1000
2025-01-07,X,115,115,115,115,1000
2025-01-08,X,105,105,105,105,1000
"""
STRATEGY = "def on_bar(history, params): return params['targets'][len(history.close) - 1], {}"
GRID = {
    "fee_bps": [2, 7],
    "slippage_bps": [5],
    "max_volume_share": [None, 0.1],
    "execution_delay_sessions": [1, 2],
}


class ScenarioTest(unittest.TestCase):
    def setUp(self):
        self.dataset = read_csv(BARS, "scenario fixture")
        self.settings = Settings(1000, 2, 5, 2)
        self.candidate = self.run_with_targets("Candidate", [1, 0, 1, 0, 1])
        self.baseline = self.run_with_targets("Baseline", [0.5] * 5)

    def run_with_targets(self, name, targets):
        return execute(name, self.dataset, self.dataset.bars, STRATEGY,
                       {"targets": targets}, self.settings)

    def test_delay_uses_original_signal_and_keeps_pending_targets(self):
        settings = replace(self.settings, execution_delay_sessions=2, max_volume_share=0.1)
        result = run_backtest(self.dataset.bars, STRATEGY, self.candidate.params, settings)
        buy, sell, rebuy, *pending = result.ledger.order_ledger.itertuples(index=False)
        self.assertEqual(buy.signal_date, pd.Timestamp("2025-01-02"))
        self.assertEqual(buy.execution_date, pd.Timestamp("2025-01-06"))
        self.assertEqual(buy.volume_limit, 2)
        self.assertEqual(buy.status, "Partially filled")
        self.assertEqual(sell.execution_date, pd.Timestamp("2025-01-07"))
        self.assertEqual(rebuy.execution_date, pd.Timestamp("2025-01-08"))
        self.assertEqual(result.ledger.fills.iloc[0]["reference_price"], 110)
        self.assertEqual([order.status for order in pending], ["Unfilled", "Unfilled"])
        self.assertTrue(all(pd.isna(order.execution_date) for order in pending))

    def test_original_case_matches_saved_comparison_and_links_fills(self):
        with patch("workbench.engine.evaluate_signals", wraps=evaluate_signals) as evaluated:
            report = run_scenarios(self.candidate, self.baseline, GRID, window="full")
        self.assertEqual(evaluated.call_count, 2)
        self.assertEqual(len(report.scenarios), 8)
        self.assertEqual(len(report.daily), 8 * len(self.dataset.bars))
        saved = compare(self.candidate, self.baseline, ComparisonSettings(window="full"))
        original = report.scenarios.iloc[0]
        self.assertAlmostEqual(original["cumulative_return_difference"],
                               saved.summary["paired"]["cumulative_return_difference"])
        self.assertAlmostEqual(original["candidate_net_pnl"], saved.summary["execution"]["candidate"]["net_pnl"])
        capped = report.scenarios.iloc[3]
        self.assertLess(capped["candidate_quantity_fill_rate"], 1)
        linked = report.fills.merge(report.orders, left_on=["scenario_id", "role", "order_id"],
                                    right_on=["scenario_id", "role", "id"], validate="one_to_one")
        self.assertEqual(len(linked), len(report.fills))
        with ZipFile(BytesIO(export_scenarios(report))) as bundle:
            self.assertEqual(set(bundle.namelist()),
                             {"scenario_manifest.json", "scenarios.csv", "daily.csv", "orders.csv", "fills.csv"})

    def test_flat_policy_and_delay_entirely_beyond_data(self):
        flat = self.run_with_targets("Flat", [0] * 5)
        grid = {**GRID, "fee_bps": [2], "max_volume_share": [None], "execution_delay_sessions": [9]}
        report = run_scenarios(self.candidate, flat, grid, window="full")
        self.assertTrue(report.fills.empty)
        self.assertTrue(report.scenarios["candidate_quantity_fill_rate"].isna().all())
        self.assertEqual(report.scenarios.iloc[0]["cumulative_return_difference"], 0)
        self.assertTrue(report.orders["status"].eq("Unfilled").all())

    def test_grid_validation_runs_before_strategy_code(self):
        broken = replace(self.candidate, code="raise AssertionError('must not execute')")
        for invalid in ({"execution_delay_sessions": [True]}, {"max_volume_share": [1.01]},
                        {"fee_bps": [2, 2]}, {"slippage_bps": list(range(9))}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                run_scenarios(broken, self.baseline, {**GRID, **invalid})

    def test_cli_export_and_delayed_backtest_replay(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            candidate, baseline, grid, report = [root / name for name in
                                                 ("candidate.zip", "baseline.zip", "grid.json", "report.zip")]
            delayed_settings = replace(self.settings, execution_delay_sessions=2)
            delayed = execute("Delayed", self.dataset, self.dataset.bars, STRATEGY,
                              self.candidate.params, delayed_settings)
            candidate.write_bytes(export(delayed))
            baseline.write_bytes(export(self.baseline))
            grid.write_text(json.dumps(GRID))
            self.assertEqual(replay(candidate)[1], [])
            self.assertEqual(main(["scenarios", str(candidate), str(baseline), "--grid", str(grid),
                                   "--out", str(report)]), 0)
            with ZipFile(report) as bundle:
                manifest = json.loads(bundle.read("scenario_manifest.json"))
            self.assertEqual(manifest["window"]["sessions"], 2)
