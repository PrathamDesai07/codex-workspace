from pathlib import Path
import tempfile
import unittest

import pandas as pd

from workbench.data import read_csv
from workbench.engine import Settings, performance, run_backtest
from workbench.experiment import execute, replay
from workbench.storage import export, load, save


BARS = b"""date,symbol,open,high,low,close,volume
2025-01-02,001,100,100,100,100,20
2025-01-03,001,100,110,100,110,0
2025-01-06,001,110,120,110,120,5000
2025-01-07,001,120,125,120,125,50
2025-01-08,001,130,130,130,130,100
"""

STRATEGY = """
def on_bar(history, params):
    targets = (1, 0, 240 / 1038, 0, 1)
    return targets[len(history.close) - 1], {}
"""


class DailyLedgerTest(unittest.TestCase):
    def setUp(self):
        self.dataset = read_csv(BARS, "ledger fixture")
        self.settings = Settings(1000, 100, 0, 2, max_volume_share=0.1)

    def test_partial_rejected_completed_and_unfilled_orders_reconcile(self):
        result = run_backtest(self.dataset.bars, STRATEGY, {}, self.settings)
        ledger = result.ledger
        self.assertEqual(
            ledger.order_ledger["status"].tolist(),
            ["Partially filled", "Rejected", "Filled", "Unfilled"],
        )
        buy, rejected, sell, pending = ledger.order_ledger.itertuples(index=False)
        self.assertEqual(buy.signal_date, pd.Timestamp("2025-01-02"))
        self.assertEqual(buy.execution_date, pd.Timestamp("2025-01-03"))
        self.assertAlmostEqual(buy.requested_quantity, 1000 / 101)
        self.assertAlmostEqual(buy.remaining_quantity, 1000 / 101 - 2)
        self.assertEqual(rejected.execution_date, pd.Timestamp("2025-01-06"))
        self.assertEqual(rejected.volume_limit, 0)
        self.assertEqual(rejected.remaining_quantity, 2)
        self.assertEqual(sell.remaining_quantity, 0)
        self.assertTrue(pd.isna(pending.execution_date))

        self.assertEqual(ledger.fills["order_id"].tolist(), [buy.id, sell.id])
        self.assertEqual(ledger.fills["quantity"].tolist(), [2, 2])
        self.assertEqual(ledger.fills["fee"].tolist(), [2, 2.6])
        self.assertAlmostEqual(ledger.fills["realized_pnl"].iloc[-1], 55.4)
        self.assertEqual(ledger.cash["event"].tolist(), ["Starting capital", "Buy", "Sell"])
        self.assertEqual(ledger.cash["fill_id"].dropna().tolist(), [1, 2])
        for actual, expected in zip(ledger.cash["cash_change"], [1000, -202, 257.4]):
            self.assertAlmostEqual(actual, expected)
        self.assertAlmostEqual(ledger.cash["balance"].iloc[-1], 1055.4)

        self.assertEqual(ledger.positions["quantity"].tolist(), [0, 2, 2, 2, 0])
        self.assertEqual(ledger.positions["average_cost"].tolist(), [0, 101, 101, 101, 0])
        self.assertEqual(ledger.positions["unrealized_pnl"].tolist(), [0, 18, 38, 48, 0])
        pd.testing.assert_series_equal(
            result.equity["equity"], result.equity["cash"] + ledger.positions["market_value"],
            check_names=False,
        )
        self.assertEqual(result.equity["equity"].iloc[:4].tolist(), [1000, 1018, 1038, 1048])
        self.assertAlmostEqual(result.equity["equity"].iloc[-1], 1055.4)
        metrics = performance(result, self.settings)
        self.assertEqual(metrics["Fills"], 2)
        self.assertAlmostEqual(metrics["Trading costs"], 4.6)
        self.assertAlmostEqual(metrics["Net return"], 0.0554)

    def test_saved_ledger_replays_from_export(self):
        run = execute("Capped fills", self.dataset, self.dataset.bars, STRATEGY, {}, self.settings)
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "history.sqlite3"
            bundle = Path(folder) / "run.zip"
            save(run, database)
            restored = load(run.id, database)
            self.assertEqual(restored.result.ledger.fills["symbol"].tolist(), ["001", "001"])
            bundle.write_bytes(export(restored))
            replayed, differences = replay(bundle)
        self.assertEqual(differences, [])
        self.assertEqual(replayed.settings.max_volume_share, 0.1)
        self.assertEqual(replayed.result.ledger.fills["id"].tolist(), [1, 2])
