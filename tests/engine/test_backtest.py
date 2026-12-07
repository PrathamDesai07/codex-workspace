import tempfile
import unittest
from pathlib import Path

from workbench.data import read_csv
from workbench.engine import Settings, performance, run_backtest
from workbench.storage import experiment, list_runs, load, save

BARS = b"""date,symbol,open,high,low,close,volume
2025-01-02,ABC,100,105,98,103,300
2025-01-03,ABC,110,115,105,112,500
2025-01-06,ABC,120,125,116,122,700
2025-01-07,ABC,124,126,120,123,900
"""
STRATEGY = """
def on_bar(history, params):
    allocations = (1, 1, 0, 1)
    assert len(history.close) == len(history.date)
    assert history.close.base is None and not history.close.flags.writeable
    return allocations[len(history.close) - 1], {"Close seen": history.close[-1]}
"""


class BacktestTest(unittest.TestCase):
    def setUp(self):
        self.dataset = read_csv(BARS, "test fixture")
        self.settings = Settings(1_000, 10, 100, 2)

    def test_next_open_fees_cash_and_unfilled_last_order(self):
        result = run_backtest(self.dataset.bars, STRATEGY, {}, self.settings)
        buy, sell, pending = (row for _, row in result.orders.iterrows())
        self.assertEqual(result.equity["equity"].iloc[0], 1000)
        self.assertEqual(buy["fill_date"].date().isoformat(), "2025-01-03")
        self.assertAlmostEqual(buy["fill_price"], 111.10)
        self.assertAlmostEqual(buy["quantity"], 1000 / (111.10 * 1.001))
        self.assertAlmostEqual(result.equity["cash"].iloc[1], 0)
        self.assertEqual(sell["fill_date"].date().isoformat(), "2025-01-07")
        self.assertAlmostEqual(sell["fill_price"], 122.76)
        self.assertAlmostEqual(sell["realized_pnl"], result.equity["equity"].iloc[-1] - 1000)
        self.assertEqual(pending["status"], "Unfilled")
        self.assertEqual(result.signals["Close seen"].tolist(), [103, 112, 122, 123])
        holdout = performance(result, self.settings, start=2)
        self.assertEqual(holdout["Fills"], 1)
        self.assertAlmostEqual(
            holdout["Net return"],
            result.equity["equity"].iloc[-1] / result.equity["equity"].iloc[1] - 1,
        )

    def test_persisted_snapshot_produces_the_same_results(self):
        bars = self.dataset.bars
        result = run_backtest(bars, STRATEGY, {}, self.settings)
        original = experiment("Test", self.dataset.source, self.dataset.sha256, STRATEGY, {}, self.settings, bars, result)
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "history.sqlite3"
            save(original, database)
            self.assertEqual(list(list_runs(database)), [original.id])
            restored = load(original.id, database)
        replay = run_backtest(restored.bars, restored.code, restored.params, restored.settings)
        self.assertEqual(restored.data_hash, original.data_hash)
        self.assertEqual(replay.equity.to_csv(index=False), restored.result.equity.to_csv(index=False))
        self.assertEqual(replay.orders.to_csv(index=False), restored.result.orders.to_csv(index=False))

    def test_flat_strategy_has_no_fills(self):
        result = run_backtest(self.dataset.bars, "def on_bar(history, params): return 0, {}", {}, self.settings)
        metrics = performance(result, self.settings)
        self.assertTrue(result.orders.empty)
        self.assertEqual(metrics["Net return"], 0)
        self.assertEqual(metrics["Trading costs"], 0)
        self.assertEqual(metrics["Fills"], 0)


if __name__ == "__main__":
    unittest.main()
