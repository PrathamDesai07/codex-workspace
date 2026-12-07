from decimal import Decimal
from io import BytesIO
import json
import unittest

import pandas as pd

from workbench.portfolio.bundles import export_portfolio, load_portfolio
from workbench.portfolio.conformance import CASES, run_case
from workbench.portfolio.decision import decision_replay
from workbench.portfolio.engine import DecisionEdit, run_portfolio
from workbench.portfolio.paper_pnl import paper_pnl_bridge
from workbench.portfolio.research import capacity_sweep, forecast_outcomes, forecast_summary
from workbench.portfolio.venue import stress_snapshot, venue_report


def portfolio(name="rotation"):
    _, data = run_case(name)
    return load_portfolio(BytesIO(data))


def venue_plan():
    return json.loads((CASES.parent / "examples" / "tokyo-new-york.json").read_text())


class DecisionReplayTest(unittest.TestCase):
    def test_full_book_difference_reconciles_across_instruments(self):
        bundle = portfolio()
        edit = DecisionEdit(pd.Timestamp("2025-01-02"), "A", "skip")
        result = decision_replay(bundle, edit)
        self.assertEqual(result["baseline_net_pnl"], 32.)
        self.assertEqual(result["edited_net_pnl"], 10.)
        self.assertEqual([row["decision_value"] for row in result["symbol_pnl"]], [20., 2.])
        self.assertEqual(result["decision_value"], 22.)
        self.assertEqual(result["first_downstream_order"]["date"], "2025-01-06")
        self.assertEqual(bundle.result.orders.iloc[0].status, "Filled")

    def test_account_aware_strategy_responds_to_edited_holdings(self):
        old = portfolio()
        code = """def on_session(history, params, *, account):
    if len(history['A'].date) == 1: return {'A': 1.}
    return {'B': 1.} if account.equity > 105 else {}
"""
        run = run_portfolio(old.bars, code, {}, old.settings)
        data = export_portfolio(old.bars, code, {}, old.settings, run)
        result = decision_replay(load_portfolio(BytesIO(data)), DecisionEdit(pd.Timestamp("2025-01-02"), "A", "skip"))
        self.assertEqual(result["edited_net_pnl"], 0.)
        changed = result["changed_order_events"]
        self.assertTrue(any(e["symbol"] == "B" and e["event"] == "Target change" and e["candidate"] is None
                            for e in changed))

    def test_resize_delay_and_supersession(self):
        bundle = portfolio()
        day = pd.Timestamp("2025-01-02")
        resized = decision_replay(bundle, DecisionEdit(day, "A", "resize", target=0.5))
        self.assertAlmostEqual(resized["edited_net_pnl"], 21.)
        delayed = decision_replay(bundle, DecisionEdit(day, "A", "delay", extra_sessions=2))
        self.assertEqual(delayed["edited_net_pnl"], 10.)
        unchanged = decision_replay(bundle, DecisionEdit(day, "A", "resize", target=1.))
        self.assertIsNone(unchanged["first_difference"])
        with self.assertRaisesRegex(ValueError, "no changed target"):
            decision_replay(bundle, DecisionEdit(day, "B", "skip"))
        skipped = decision_replay(portfolio("closed_venue"), DecisionEdit(pd.Timestamp("2025-01-06"), "B", "skip"))
        self.assertEqual(skipped["edited_net_pnl"], 10.)  # The older buy survives on the next open.

    def test_baseline_must_reproduce_before_edit(self):
        bundle = portfolio()
        bundle.files["parameters.json"] = b'{"targets":{}}'
        with self.assertRaises(ValueError):
            decision_replay(bundle, DecisionEdit(pd.Timestamp("2025-01-02"), "A", "skip"))


class VenueReplayTest(unittest.TestCase):
    def test_settlement_fx_and_joint_shock(self):
        report = venue_report(venue_plan())
        result = {row["order_id"]: row for row in report["timeline"] if row["event"] in {"fill", "rejected"}}
        self.assertEqual([result[k]["reason"] for k in ("early-tokyo", "before-settlement")],
                         ["Insufficient settled cash"] * 2)
        self.assertEqual(result["after-settlement"]["event"], "fill")
        account = next(s for s in report["accounts"] if s["at"] == result["sell-us"]["at"])
        self.assertEqual(account["unsettled_cash"], {"USD": "1050"})
        self.assertEqual(account["equity"], "1050")
        self.assertEqual(account["settled_cash"]["USD"], "0")
        self.assertEqual(Decimal(report["accounts"][-1]["equity"]), Decimal("1034.35"))
        self.assertEqual(Decimal(report["stress"]["pnl"]), Decimal("-141.28075"))
        self.assertEqual(report["pending_order_ids"], [])
        plan = venue_plan()
        for key in ("orders", "quotes", "fx"):
            plan[key].reverse()
        self.assertEqual(report, venue_report(plan))

    def test_no_same_instant_retroactive_or_stale_quote_fills(self):
        plan = venue_plan()
        plan.pop("stress")
        plan["orders"] = [dict(plan["orders"][0], at="2025-01-03T09:30:00-05:00")]
        plan["quotes"] = [plan["quotes"][0], dict(plan["quotes"][0], at="2025-01-03T09:30:01-05:00"),
                          dict(plan["quotes"][0], at="2025-01-03T12:00:00-05:00",
                               observed_at="2025-01-03T09:31:00-05:00")]
        plan["quotes"][1]["observed_at"] = plan["orders"][0]["at"]
        result = venue_report(plan)
        self.assertEqual(result["pending_order_ids"], ["open-us"])
        with self.assertRaisesRegex(ValueError, "offset"):
            plan["quotes"][0]["at"] = "2025-01-03T09:00:00"
            venue_report(plan)

    def test_stale_or_future_fx_cannot_fund_the_trade(self):
        plan = venue_plan()
        plan.pop("stress")
        plan["fx"][-1]["at"] = "2025-01-08T09:01:00+09:00"
        report = venue_report(plan)
        refusal = next(e for e in report["timeline"] if e["event"] == "rejected" and e["order_id"] == "after-settlement")
        self.assertEqual(refusal["reason"], "No fresh FX rate")
        self.assertFalse(any(e["event"] == "conversion" for e in report["timeline"]))
        self.assertEqual(report["accounts"][-1]["settled_cash"]["USD"], "1050")

    def test_simultaneous_buy_cannot_spend_same_batch_sale(self):
        plan = venue_plan()
        plan.pop("stress")
        plan["orders"] = [plan["orders"][0], plan["orders"][2],
                          dict(plan["orders"][1], at=plan["orders"][2]["at"], id="zz-tokyo")]
        sell = plan["quotes"][1]
        sell["settles_at"] = sell["at"]
        plan["quotes"] = [plan["quotes"][0], sell, dict(plan["quotes"][2], at=sell["at"])]
        plan["fx"] = [dict(plan["fx"][0], at=sell["at"])]
        report = venue_report(plan)
        self.assertEqual(report["accounts"][-1]["settled_cash"]["USD"], "1050")
        self.assertTrue(any(e["event"] == "rejected" and e["reason"] == "Insufficient settled cash"
                            for e in report["timeline"]))

    def test_unpriced_foreign_cash_is_visible_and_blocks_stress(self):
        plan = venue_plan()
        plan.pop("stress")
        plan["cash"]["EUR"] = 25
        report = venue_report(plan)
        snap = report["accounts"][-1]
        self.assertIsNone(snap["equity"])
        self.assertEqual(snap["missing_fx"], ["EUR"])
        with self.assertRaisesRegex(ValueError, "missing FX"):
            stress_snapshot(snap, "USD", {}, {})


class AttributionTest(unittest.TestCase):
    def test_paper_quantity_timing_price_fees_and_external_residual(self):
        bundle = portfolio()
        result = bundle.result
        template = result.orders.assign(fill_price=result.orders.id.map(result.fills.set_index("order_id").price), fee=0.)
        template.loc[0, ["filled_quantity", "fill_price", "execution_date", "fee"]] = [8, 12.5, pd.Timestamp("2025-01-06"), 1]
        template.loc[1, "filled_quantity"] = 8
        report = paper_pnl_bridge(bundle, template, 106.)
        parts = report["components"]
        self.assertEqual([parts[k] for k in ("quantity_and_side", "timing", "execution_price", "fees_known")],
                         [-4., -16., -4., -1.])
        self.assertEqual(report["unexplained"], -1.)
        self.assertEqual(report["missing_inputs"], [])
        no_fees = paper_pnl_bridge(bundle, template.drop(columns="fee"))
        self.assertIsNone(no_fees["unexplained"])
        self.assertIn("Missing paper fee", no_fees["missing_inputs"])

    def test_unmatched_records_keep_their_own_contribution(self):
        bundle = portfolio()
        result = bundle.result
        paper = result.orders.assign(fill_price=result.orders.id.map(result.fills.set_index("order_id").price)).iloc[1:]
        report = paper_pnl_bridge(bundle, paper)
        self.assertEqual(report["components"]["unmatched_fills"], -20.)
        self.assertEqual(report["rows"][0]["difference"], "Missing paper record")

    def test_capital_constraints_and_calibration_use_matured_observations(self):
        bundle = portfolio()
        sweep = capacity_sweep(bundle, {"max_volume_share": [0.5]}).iloc[0]
        self.assertEqual((sweep.first_limited_date, sweep.first_limited_symbol), ("2025-01-03", "A"))
        self.assertAlmostEqual(sweep.net_pnl, 12.2)
        rows = forecast_outcomes(bundle, 1, [])
        summary = forecast_summary(rows, "forward_return").iloc[0]
        valid = rows.dropna(subset=["forward_return"])
        self.assertEqual(summary.matured, len(valid))
        self.assertAlmostEqual(summary.forecast_bias, (valid.score - valid.forward_return).mean())
        self.assertAlmostEqual(summary.rmse, ((valid.score - valid.forward_return)**2).mean()**0.5)
