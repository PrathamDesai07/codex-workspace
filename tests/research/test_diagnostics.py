from dataclasses import replace
from io import BytesIO
import json
import unittest
from zipfile import ZipFile

import pandas as pd

from workbench.data import read_csv
from workbench.research.diagnostics import export_trade_diagnostics, trade_diagnostics
from workbench.engine import Settings
from workbench.experiment import execute


BARS = b"""date,symbol,open,high,low,close,volume
2025-01-02,ABC,100,101,99,100,20
2025-01-03,ABC,100,101,89,90,10
2025-01-06,ABC,90,111,88,110,10
2025-01-07,ABC,110,121,109,120,500
2025-01-08,ABC,130,1000,1,1000,20
2025-01-09,ABC,50,56,49,55,10
2025-01-10,ABC,55,56,44,45,100
"""
STRATEGY = "def on_bar(history, params): return [1, .8, .05, 0, 1, 1, 1][len(history.close) - 1], {}"


class TradeDiagnosticsTest(unittest.TestCase):
    def setUp(self):
        self.dataset = read_csv(BARS, "episode fixture")
        self.settings = Settings(1000, 100, 0, 2, max_volume_share=0.1)
        self.run = execute("Episodes", self.dataset, self.dataset.bars, STRATEGY, {}, self.settings)

    def test_scale_in_and_partial_exit_form_one_closed_episode(self):
        report = trade_diagnostics(self.run)
        closed, opened = report.episodes.itertuples(index=False)
        self.assertEqual(closed.status, "Closed")
        self.assertEqual(closed.entry_date, pd.Timestamp("2025-01-03"))
        self.assertEqual(closed.exit_date, pd.Timestamp("2025-01-08"))
        self.assertEqual((closed.sessions, closed.fills, closed.remaining_shares), (4, 4, 0))
        self.assertAlmostEqual(closed.net_pnl, 73.4)
        self.assertAlmostEqual(closed.mae, 22.9)
        self.assertAlmostEqual(closed.mfe, 73.4)
        self.assertAlmostEqual(closed.fees, 6.6)
        self.assertAlmostEqual(closed.net_pnl_bps, 3670)
        close_day = report.path.loc[
            (report.path["episode_id"] == closed.episode_id) & (report.path["date"] == closed.exit_date)
        ]
        self.assertEqual(close_day["event"].tolist(), ["Sell fill"])
        self.assertEqual(close_day["price"].tolist(), [130])
        realized = self.run.result.ledger.fills.loc[:3, "realized_pnl"].sum()
        self.assertAlmostEqual(closed.net_pnl, realized)

        self.assertEqual(opened.status, "Open")
        self.assertTrue(pd.isna(opened.exit_date))
        self.assertEqual(opened.last_session, pd.Timestamp("2025-01-10"))
        self.assertEqual(opened.remaining_shares, 2)
        self.assertAlmostEqual(opened.net_pnl, -11)
        self.assertAlmostEqual(opened.mae, 11)
        self.assertAlmostEqual(opened.mfe, 9)

    def test_legacy_order_summary_produces_the_same_path(self):
        legacy = replace(self.run, result=replace(self.run.result, ledger=None))
        new, old = trade_diagnostics(self.run), trade_diagnostics(legacy)
        pd.testing.assert_frame_equal(new.episodes, old.episodes)
        pd.testing.assert_frame_equal(new.path, old.path)

    def test_empty_run_and_filtered_export(self):
        flat = execute("Flat", self.dataset, self.dataset.bars,
                       "def on_bar(history, params): return 0, {}", {}, self.settings)
        diagnostics = trade_diagnostics(flat)
        self.assertTrue(diagnostics.episodes.empty)
        self.assertTrue(diagnostics.path.empty)
        self.assertTrue(diagnostics.fills.empty)

        report = trade_diagnostics(self.run)
        with ZipFile(BytesIO(export_trade_diagnostics(self.run, report, [2]))) as bundle:
            manifest = json.loads(bundle.read("trade_diagnostics.json"))
            self.assertEqual(manifest["run_id"], self.run.id)
            self.assertEqual(manifest["episode_ids"], [2])
            for name in ("episodes", "path", "fills"):
                table = pd.read_csv(BytesIO(bundle.read(f"{name}.csv")))
                self.assertEqual(table["episode_id"].unique().tolist(), [2])
