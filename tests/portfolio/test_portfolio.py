from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

import pandas as pd

from workbench.cli import main
from workbench.data import read_csv
from workbench.portfolio.engine import EQUAL_WEIGHT, PortfolioSettings, run_portfolio
from workbench.portfolio.bundles import replay_portfolio


BARS = b"""date,symbol,open,high,low,close,volume
2025-01-02,XNYS:AAA,100,100,100,100,100
2025-01-02,XTKS:BBB,50,50,50,50,20
2025-01-03,XNYS:AAA,100,100,100,100,100
2025-01-03,XTKS:BBB,50,50,50,50,200
2025-01-06,XNYS:AAA,100,120,100,120,100
2025-01-07,XNYS:AAA,120,120,120,120,100
2025-01-07,XTKS:BBB,50,60,50,60,200
"""


class PortfolioTest(unittest.TestCase):
    def setUp(self):
        self.bars = read_csv(BARS, "portfolio fixture").bars
        self.settings = PortfolioSettings(1_000, "USD")

    def run_strategy(self, code=EQUAL_WEIGHT, **kwargs):
        return run_portfolio(self.bars, code, {}, replace(self.settings, **kwargs))

    def test_shared_cash_scales_competing_buys_and_books_costs(self):
        result = self.run_strategy(fee_bps=100, slippage_bps=100)
        fills = result.fills
        self.assertEqual(fills["symbol"].tolist(), ["XNYS:AAA", "XTKS:BBB"])
        self.assertEqual(result.orders["status"].tolist(), ["Partially filled", "Partially filled"])
        self.assertTrue(result.orders["reason"].eq("Shared cash limit").all())
        self.assertAlmostEqual(fills.iloc[0]["quantity"] / 5, fills.iloc[1]["quantity"] / 10)
        self.assertAlmostEqual(fills["cash_change"].sum(), -1_000)
        self.assertAlmostEqual(result.equity["cash"].iloc[-1], 0)
        self.assertAlmostEqual(fills["fee"].sum(), 1_000 / 101)
        self.assertAlmostEqual(fills["slippage"].sum(), fills["quantity"].dot(fills["reference_price"]) * 0.01)

    def test_distinct_sessions_and_stale_marks_reconcile(self):
        result = self.run_strategy()
        positions = result.positions.set_index(["date", "symbol"])
        stale = positions.loc[(pd.Timestamp("2025-01-06"), "XTKS:BBB")]
        self.assertEqual(stale["marked_on"], pd.Timestamp("2025-01-03"))
        self.assertEqual(stale["market_value"], 500)
        curve = result.equity.set_index("date")
        marked = positions["market_value"].groupby("date").sum().reindex(curve.index, fill_value=0)
        pd.testing.assert_series_equal(curve["equity"], curve["cash"] + marked, check_names=False)
        self.assertEqual(curve["equity"].tolist(), [1000, 1000, 1100, 1200])

    def test_delayed_market_orders_are_superseded_and_never_fill_without_a_bar(self):
        code = """def on_session(history, params):
            a = history["XNYS:AAA"]
            assert not a.close.flags.writeable
            if len(a.close) == 1:
                return {}
            if len(a.close) == 2:
                return {"XTKS:BBB": .5}
            if len(a.close) == 3:
                assert len(history["XTKS:BBB"].close) == 2
                return {"XTKS:BBB": 1}
            return {}
        """
        result = self.run_strategy(code)
        self.assertEqual(result.orders["status"].tolist(), ["Superseded", "Filled", "Unfilled"])
        self.assertTrue(pd.isna(result.orders["execution_date"].iloc[0]))
        self.assertEqual(result.fills["execution_date"].tolist(), [pd.Timestamp("2025-01-07")])
        self.assertEqual(result.fills["quantity"].tolist(), [20])
        self.assertEqual(result.orders["known_volume"].iloc[1], 200)

    def test_same_open_sales_fund_buys(self):
        code = """def on_session(history, params):
            if len(history["XNYS:AAA"].close) < 3:
                return {"XNYS:AAA": 1}
            return {"XTKS:BBB": 1}
        """
        result = self.run_strategy(code)
        self.assertEqual(result.fills["side"].tolist(), ["Buy", "Sell", "Buy"])
        self.assertEqual(result.fills["cash_after"].tolist(), [0, 1200, 0])
        self.assertEqual(result.fills["quantity"].tolist(), [10, 10, 24])

    def test_fill_cap_uses_volume_known_when_target_was_issued(self):
        result = self.run_strategy(max_volume_share=0.1)
        order = result.orders.set_index("symbol").loc["XTKS:BBB"]
        self.assertEqual(order["known_volume"], 20)
        self.assertEqual(order["requested_quantity"], 10)
        self.assertEqual(order["filled_quantity"], 2)
        self.assertEqual(order["reason"], "Participation cap")

    def test_rejects_unknown_instruments_and_leverage(self):
        for expression in ('{"unknown": 1}', '{"XNYS:AAA": 1, "XTKS:BBB": 1}', '{"XNYS:AAA": -1}'):
            with self.subTest(expression=expression), self.assertRaisesRegex(ValueError, "Strategy on 2025-01-02"):
                self.run_strategy(f"def on_session(history, params): return {expression}")

    def test_cli_exports_and_replays_without_external_history(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            data, bundle, changed = root / "bars.csv", root / "portfolio.zip", root / "edited.zip"
            data.write_bytes(BARS)
            self.assertEqual(main(["portfolio", "--csv", str(data), "--currency", "EUR", "--out", str(bundle)]), 0)
            data.unlink()
            self.assertEqual(main(["portfolio-replay", str(bundle)]), 0)
            with ZipFile(bundle) as archive, ZipFile(changed, "w") as copy:
                settings = json.loads(archive.read("settings.json"))
                self.assertEqual(settings["currency"], "EUR")
                for name in archive.namelist():
                    content = b"{}" if name == "settings.json" else archive.read(name)
                    copy.writestr(name, content)
            with self.assertRaisesRegex(ValueError, "checksums"):
                replay_portfolio(changed)
