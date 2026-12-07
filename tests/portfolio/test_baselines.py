from contextlib import redirect_stdout
from dataclasses import replace
from io import BytesIO, StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

import numpy as np
import pandas as pd

from workbench.cli import main
from workbench.data import read_csv
from workbench.portfolio.baseline_models import ARMS, BaselinePlan
from workbench.portfolio.baselines import compare_baselines, variance_comparison
from workbench.portfolio.bundles import load_portfolio, replay_portfolio
from workbench.portfolio.engine import PortfolioSettings
from workbench.research.controls import single_controls
from workbench.engine import Settings
from workbench.experiment import execute
from workbench.storage import export


def market():
    dates = pd.bdate_range("2025-01-02", periods=5)
    a = [(10, 10), (10, 10), (10, 10), (10, 20), (20, 10)]
    rows = []
    for dt, (first, last) in zip(dates, a, strict=True):
        for symbol, o, c in (("A", first, last), ("B", 10, 10)):
            rows.append(dict(date=dt, symbol=symbol, open=o, close=c, high=max(o, c), low=min(o, c), volume=100))
    return read_csv(pd.DataFrame(rows).to_csv(index=False).encode(), "fixture")


PLAN = BaselinePlan(fast=1, slow=2, vol_lookback=2, rebalance_sessions=1, variance_horizon=1)
ACCOUNT = PortfolioSettings(100., "USD")
COMPONENTS = """def select_assets(history, params, *, account):
    return ["A"] if account.cash >= 90 else list(history)
def size_positions(history, active, params, *, account):
    return {s: params["parameters"]["budget"] / len(active) for s in active}
"""


class BaselinesTest(unittest.TestCase):
    def test_rebalance_drift_and_cash_are_different_executable_policies(self):
        report = compare_baselines(market().bars, ACCOUNT, PLAN)
        metrics = report.summary["metrics"]
        self.assertEqual(metrics["cash"]["net_pnl"], 0.)
        self.assertEqual(metrics["buy_hold"]["fills"], 2)
        self.assertAlmostEqual(metrics["buy_hold"]["net_pnl"], 0.)
        self.assertAlmostEqual(metrics["passive_equal"]["net_pnl"], 12.5)
        self.assertEqual(report.summary["first_decision"], "2025-01-06")
        trace = report.summary["first_order_differences"][-1]["first"]
        self.assertEqual((trace["date"], trace["event"]), ("2025-01-07", "Target change"))
        # More frequent scheduling must not supersede an identical order awaiting a later open.
        delayed = compare_baselines(market().bars, replace(ACCOUNT, execution_delay_sessions=2), PLAN)
        self.assertEqual(delayed.runs["passive_equal"].fills.execution_date.tolist(), [pd.Timestamp("2025-01-08")] * 2)

    def test_callbacks_and_interaction_reconcile_with_costs_and_cash_limits(self):
        plan = replace(PLAN, parameters={"budget": .4})
        report = compare_baselines(market().bars, replace(ACCOUNT, fee_bps=20, max_volume_share=.035), plan, COMPONENTS)
        effects = report.summary["pnl_effects"]
        self.assertAlmostEqual(sum(effects[k] for k in ("signal_at_equal_weight", "sizing_under_passive", "interaction")),
                               effects["full_minus_passive_equal"])
        full = report.runs["full"]
        day_one = full.orders[full.orders.signal_date == pd.Timestamp("2025-01-06")]
        self.assertEqual(day_one[["symbol", "target"]].values.tolist(), [["A", .4]])
        self.assertGreater(report.summary["metrics"]["full"]["fees"], 0.)
        self.assertLess(report.summary["metrics"]["full"]["mean_exposure"], 1.)
        self.assertTrue(report.runs["signal_equal"].orders.status.eq("Partially filled").any())

    def test_late_listing_and_start_use_available_history(self):
        bars = market().bars
        bars = bars.loc[(bars.symbol == "A") | (bars.date >= pd.Timestamp("2025-01-06"))]
        plan = replace(PLAN, start="2025-01-07")
        report = compare_baselines(bars, ACCOUNT, plan)
        self.assertEqual(set(report.runs["buy_hold"].orders.symbol), {"A"})
        self.assertFalse((report.runs["full"].orders.signal_date < pd.Timestamp(plan.start)).any())
        self.assertEqual(report.runs["passive_equal"].orders.query("symbol == 'B'").signal_date.tolist(),
                         [pd.Timestamp("2025-01-08")])
        with self.assertRaisesRegex(ValueError, "observed bars"):
            compare_baselines(bars, ACCOUNT)

    def test_capped_sizing_leaves_residual_in_cash(self):
        report = compare_baselines(market().bars, ACCOUNT, replace(PLAN, weight_cap=.2))
        orders = report.runs["passive_sizing"].orders
        first = orders[orders.signal_date == pd.Timestamp("2025-01-06")]
        self.assertEqual(first.target.tolist(), [.2, .2])
        self.assertEqual(report.runs["passive_sizing"].equity.cash.iloc[3], 60.)

    def test_forecast_alignment_zero_variance_and_immature_outcomes(self):
        data = market().bars
        rows, summary = variance_comparison(data, PLAN, pd.Timestamp("2025-01-06"))
        a = rows.loc[rows.symbol == "A"].reset_index(drop=True)
        squared = np.log(2.)**2
        self.assertEqual(a.at[0, "persistence"], 0.)
        self.assertAlmostEqual(a.at[0, "realized"], squared)
        self.assertAlmostEqual(a.at[1, "persistence"], squared / 2)
        self.assertAlmostEqual(a.at[1, "ewma"], squared * (1 - PLAN.ewma_decay))
        self.assertTrue(np.isnan(a.at[2, "realized"]))
        self.assertEqual(summary[0]["matured"], 4)
        self.assertTrue(np.isfinite(summary[0]["mean_qlike"]))
        self.assertEqual(summary[0]["qlike_forecasts_floored"], 3)
        truncated, _ = variance_comparison(data[data.date < data.date.max()], PLAN, pd.Timestamp("2025-01-06"))
        pd.testing.assert_frame_equal(rows.iloc[:4][["date", "symbol", "persistence", "ewma"]],
                                      truncated[["date", "symbol", "persistence", "ewma"]])
        _, empty = variance_comparison(data, replace(PLAN, variance_horizon=20), pd.Timestamp("2025-01-06"))
        self.assertIsNone(empty[0]["mean_qlike"])

    def test_export_replay_archive_reference_and_cli(self):
        with TemporaryDirectory() as tmp, redirect_stdout(StringIO()):
            root = Path(tmp)
            path = root / "bars.csv"
            path.write_text(market().bars.to_csv(index=False))
            plan = root / "plan.json"
            plan.write_text('{"fast":1,"slow":2,"vol_lookback":2,"rebalance_sessions":1}')
            archive = root / "compare.zip"
            self.assertEqual(main(["baselines", "--csv", str(path), "--plan", str(plan), "--out", str(archive)]), 0)
            with ZipFile(archive) as content:
                self.assertEqual(set(json.loads(content.read("summary.json"))["metrics"]), set(ARMS))
                self.assertIn("outcome_date", content.read("variance.csv").decode())
                for arm in ARMS:
                    with self.subTest(arm=arm):
                        self.assertEqual(replay_portfolio(BytesIO(content.read(f"runs/{arm}.zip"))), [])
                original = root / "saved.zip"
                original.write_bytes(content.read("runs/full.zip"))
            self.assertEqual(main(["baselines", "--portfolio", str(original), "--plan", str(plan),
                                   "--out", str(root / "from-save.zip")]), 0)
            with ZipFile(root / "from-save.zip") as content:
                record = json.loads(content.read("summary.json"))
                self.assertEqual(record["archived_strategy"]["metrics"], record["metrics"]["full"])
                self.assertEqual(record["archived_strategy"]["input_hashes"], load_portfolio(original).manifest["sha256"])

    def test_single_controls_match_strategy_timing_costs_and_carried_holdout(self):
        data = market()
        bars = data.bars.query("symbol == 'A'").reset_index(drop=True)
        run = execute("Always long", data, bars, "def on_bar(history, params): return 1., {}", {},
                      Settings(100., 20., 15., 2, .04, 2))
        rows = single_controls(run).set_index(["model", "window"])
        for window in ("Full", "Holdout"):
            pd.testing.assert_series_equal(rows.loc[("Buy and hold", window)], rows.loc[("Candidate", window)],
                                           check_names=False)
            self.assertEqual(rows.at[("Cash (0%)", window), "net_pnl"], 0.)
        self.assertGreater(rows.at[("Buy and hold", "Full"), "costs"], 0.)
        self.assertEqual(rows.at[("Buy and hold", "Holdout"), "fills"], 0)
        with TemporaryDirectory() as tmp, redirect_stdout(StringIO()):
            path = Path(tmp) / "run.zip"
            path.write_bytes(export(run))
            out = Path(tmp) / "controls.csv"
            self.assertEqual(main(["single-baselines", str(path), "--out", str(out)]), 0)
            self.assertEqual(len(pd.read_csv(out)), 6)
