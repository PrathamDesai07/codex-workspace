import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

import numpy as np
import pandas as pd

from workbench.cli import main
from workbench.engine import Settings
from workbench.research.walk_forward import WalkForwardPlan, run_walk_forward


STRATEGY = 'def on_bar(history, params):\n    return params["weight"], {}'
GRID = {"weight": [0, 1]}


def market():
    close = np.array([100, 100, 110, 120, 108, 96, 106, 116, 118], dtype=float)
    opens = np.r_[close[0], close[:-1]]
    return pd.DataFrame({"date": pd.bdate_range("2025-01-02", periods=len(close)),
                         "symbol": "ABC", "open": opens, "high": np.maximum(opens, close),
                         "low": np.minimum(opens, close), "close": close, "volume": 1000.0})


def walk(bars, plan=None, *, code=STRATEGY, grid=None, settings=None):
    return run_walk_forward("test", bars, code, {}, GRID if grid is None else grid,
                            settings or Settings(1200.0, 0, 0, 0), plan or WalkForwardPlan(2, 2, 2))


class WalkForwardTest(unittest.TestCase):
    def test_hand_calculated_account_switches_and_partial_final_window(self):
        bars = market()
        report = walk(bars)
        self.assertEqual(report.folds["test_sessions"].tolist(), [2, 2, 1])
        self.assertEqual(report.folds["selected_trial"].tolist(), [2, 1, 2])
        self.assertEqual(report.equity["date"].tolist(), bars["date"].iloc[4:].tolist())
        self.assertEqual(report.ledger.fills["fill_date"].tolist(), bars["date"].iloc[[4, 6, 8]].tolist())
        # Buy at 120, sell at 96, reinvest the remaining 960 at 116.
        expected = [1080, 960, 960, 960, 960 * 118 / 116]
        np.testing.assert_allclose(report.equity["equity"], expected)
        summary = report.manifest["summary"]
        self.assertAlmostEqual(summary["Net return"], expected[-1] / 1200 - 1)
        self.assertAlmostEqual(summary["Max drawdown"], -0.2)
        self.assertAlmostEqual((1 + report.folds["test_return"]).prod() - 1, summary["Net return"])

    def test_rolling_expanding_gap_and_future_mutation(self):
        bars = market()
        rolling = walk(bars, WalkForwardPlan(2, 2, 2, "rolling", 1))
        expanding = walk(bars, WalkForwardPlan(2, 2, 2, "expanding", 1))
        dates = bars.date.dt.strftime("%Y-%m-%d").tolist()
        self.assertEqual(rolling.folds["train_start"].tolist(), [dates[0], dates[2]])
        self.assertEqual(expanding.folds["train_start"].tolist(), [dates[0], dates[0]])
        self.assertEqual(rolling.folds["validation_end"].tolist(), [dates[3], dates[5]])
        self.assertEqual(rolling.folds["test_start"].tolist(), [dates[5], dates[7]])
        # Gap and test prices are invisible to the first selection.
        altered = bars.copy()
        altered.loc[4:, ["open", "high", "low", "close"]] *= 3
        changed = walk(altered, WalkForwardPlan(2, 2, 2, "rolling", 1))
        self.assertEqual(changed.manifest["selections"][0], rolling.manifest["selections"][0])
        truncated = walk(bars.iloc[:7], WalkForwardPlan(2, 2, 2, "rolling", 1))
        pd.testing.assert_frame_equal(truncated.equity, rolling.equity.iloc[:2])
        pd.testing.assert_frame_equal(truncated.signals, rolling.signals.iloc[:2])

    def test_pending_orders_cross_folds_with_costs_and_signal_volume_cap(self):
        bars = market()
        bars.loc[3, "volume"] = 10
        settings = Settings(1200., 10., 20., 0, max_volume_share=0.1, execution_delay_sessions=2)
        report = walk(bars, WalkForwardPlan(2, 2, 1), grid={"weight": [1]}, settings=settings)
        self.assertEqual(report.equity.iloc[0]["shares"], 0)
        self.assertEqual(len(report.ledger.fills), 1)
        fill = report.ledger.fills.iloc[0]
        self.assertEqual(fill["fill_date"], bars.loc[5, "date"])
        self.assertEqual(fill["quantity"], 1)
        self.assertEqual(report.ledger.order_ledger.iloc[0]["status"], "Partially filled")
        self.assertAlmostEqual(report.manifest["summary"]["Trading costs"], fill["fee"] + fill["slippage"])
        self.assertAlmostEqual(report.equity.iloc[-1]["equity"], 1200 + 118 - fill["fill_price"] - fill["fee"])

    def test_ties_errors_and_winner_only_on_test(self):
        code = """def on_bar(history, params):
    weight = params["weight"]
    if weight < 0 or (weight == 0 and len(history.close) > 4):
        raise ValueError("invalid candidate")
    return weight, {}
"""
        report = walk(market().iloc[:7], WalkForwardPlan(2, 2, 5), code=code, grid={"weight": [-1, 0, 1, 1]})
        selection = report.manifest["selections"][0]
        self.assertIn("error", selection["trials"][0])
        self.assertEqual(selection["selected_trial"], 3)
        with self.assertRaisesRegex(ValueError, "Fold 1"):
            walk(market(), code=code, grid={"weight": [-1]})
        with self.assertRaisesRegex(ValueError, "at least 5 bars"):
            walk(market().iloc[:4])
        with self.assertRaisesRegex(ValueError, "positive whole"):
            WalkForwardPlan(2, 2, 0)

    def test_cli_exports_live_ledger_and_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bars = market()
            bars.to_csv(root / "bars.csv", index=False)
            (root / "grid.json").write_text(json.dumps(GRID))
            (root / "strategy.py").write_text(STRATEGY)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                status = main(["walk-forward", "--csv", str(root / "bars.csv"), "--grid", str(root / "grid.json"),
                               "--strategy", str(root / "strategy.py"), "--train-sessions", "2",
                               "--validation-sessions", "2", "--test-sessions", "2", "--out", str(root / "wf.zip")])
            self.assertEqual(status, 0)
            summary = json.loads(output.getvalue())
            with ZipFile(root / "wf.zip") as bundle:
                manifest = json.loads(bundle.read("walk-forward.json"))
                self.assertEqual(manifest["summary"], summary["summary"])
                self.assertEqual(manifest["grid"], GRID)
                self.assertEqual(manifest["strategy"], STRATEGY)
                self.assertEqual(len(pd.read_csv(bundle.open("equity.csv"))), 5)
                self.assertEqual(len(pd.read_csv(bundle.open("fills.csv"))), summary["summary"]["Fills"])
                self.assertEqual(set(bundle.namelist()), {"walk-forward.json", "bars.csv", "signals.csv", "folds.csv",
                                                         "equity.csv", "cash.csv", "positions.csv", "fills.csv",
                                                         "order_ledger.csv"})

    def test_dashboard_matches_cli_and_clears_outdated_results(self):
        from streamlit.testing.v1 import AppTest

        root = Path(__file__).resolve().parents[2]
        app = AppTest.from_file(str(root / "app.py"), default_timeout=60).run()
        next(r for r in app.radio if r.label == "Evaluation").set_value("Walk-forward").run()
        next(r for r in app.radio if r.label == "Training window").set_value("expanding")
        next(n for n in app.number_input if n.label == "Gap before test (sessions)").set_value(2)
        next(b for b in app.button if b.label == "Run walk-forward test").click().run()
        self.assertFalse(list(app.exception) + list(app.error))
        report = app.session_state["walk_forward_report"]
        self.assertTrue(any(b.label == "Download walk-forward report" for b in app.get("download_button")))
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as output:
            status = main(["walk-forward", "--grid", str(root / "examples/selection-grid.json"),
                           "--train-sessions", "252", "--validation-sessions", "63", "--test-sessions", "63",
                           "--gap-sessions", "2", "--mode", "expanding", "--out", str(Path(tmp) / "report.zip")])
            self.assertEqual(status, 0)
            self.assertEqual(json.loads(output.getvalue())["summary"], report.manifest["summary"])
        next(n for n in app.number_input if n.label == "Test sessions per fold").set_value(21).run()
        self.assertNotIn("walk_forward_report", app.session_state)
