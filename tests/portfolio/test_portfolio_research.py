from contextlib import redirect_stdout
from dataclasses import replace
from io import BytesIO, StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

import pandas as pd

from workbench.research import registry
from workbench.cli import main
from workbench.portfolio.conformance import CASES, run_case
from workbench.portfolio.debugger import compare_portfolios
from workbench.research.observations import as_of
from workbench.portfolio.paper import reconcile
from workbench.portfolio.engine import EQUAL_WEIGHT, run_portfolio
from workbench.portfolio.bundles import checksums, export_portfolio, load_portfolio, replay_portfolio
from workbench.portfolio.research import capacity_sweep, forecast_outcomes


def example(case):
    errors, content = run_case(case)
    assert not errors, errors
    return load_portfolio(BytesIO(content))


class PortfolioResearchTest(unittest.TestCase):
    def test_public_cases_and_debugger_timeline(self):
        for name in json.loads((CASES / "cases.json").read_text()):
            with self.subTest(name=name):
                self.assertEqual(run_case(name)[0], {})
        base, cap = example("rotation"), example("volume_cap")
        self.assertIsNone(compare_portfolios(base, base)["first_difference"])
        report = compare_portfolios(base, cap)
        self.assertEqual(report["settings"], {"max_volume_share": [None, 0.5]})
        row = report["first_difference"]
        self.assertEqual((row["date"], row["event"], row["symbol"]), ("2025-01-03", "Order attempt", "A"))
        self.assertEqual(row["candidate"]["reason"], "Participation cap")
        self.assertEqual(row["baseline"]["filled"], 10.)
        self.assertEqual(row["candidate"]["filled"], 1.)
        self.assertAlmostEqual(report["differences"][-1]["candidate"]["equity"], 112.2)

    def test_archived_format_replays_and_debugger_does_not_execute_strategy(self):
        base = example("rotation")
        # Original v1 shape with no optional recorded scores or execution delay.
        result = run_portfolio(base.bars, EQUAL_WEIGHT, {}, base.settings)
        with ZipFile(BytesIO(export_portfolio(base.bars, EQUAL_WEIGHT, {}, base.settings, result))) as archive:
            manifest = json.loads(archive.read("portfolio.json"))
            files = {name: archive.read(name) for name in manifest["sha256"]}
        settings = json.loads(files["settings.json"])
        settings.pop("execution_delay_sessions")
        files["settings.json"] = json.dumps(settings).encode()
        def archive_files(path, files):
            with ZipFile(path, "w") as archive:
                manifest.update(format_version=1, engine_version="1", sha256=checksums(files))
                archive.writestr("portfolio.json", json.dumps(manifest))
                for key, value in files.items():
                    archive.writestr(key, value)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "legacy.zip"
            archive_files(path, files)
            self.assertEqual(replay_portfolio(path), [])
            files["strategy.py"] = b'raise ValueError("unexpected execution")'
            archive_files(path, files)
            loaded = load_portfolio(path)
            self.assertIsNone(compare_portfolios(loaded, loaded)["first_difference"])

    def test_forward_windows_preserve_skipped_and_unmatured_opportunities(self):
        rows = forecast_outcomes(example("rotation"), 1, [0.05]).set_index(["date", "symbol"])
        stale = rows.loc[(pd.Timestamp("2025-01-06"), "B")]
        self.assertEqual(stale.price_as_of, pd.Timestamp("2025-01-03"))
        self.assertEqual(stale.order_status, "No target change")
        self.assertAlmostEqual(stale.net_pnl, 12.)
        self.assertAlmostEqual(stale.forward_return, .1)
        self.assertEqual(rows.outcome_date.isna().sum(), 2)
        rows = forecast_outcomes(example("competing_buys"), 1, [])
        day = rows[rows.date == "2025-01-02"]
        self.assertAlmostEqual(day.net_pnl.sum(), 100.909090909091 - 100)
        self.assertAlmostEqual(day.gross_pnl.sum(), 10.)
        self.assertAlmostEqual(day.gross_pnl.sum() - day.costs.sum(), day.net_pnl.sum())

    def test_capacity_recomputes_account_dependent_targets(self):
        base = example("rotation")
        code = """def on_session(history, params, *, account):
            if len(history["A"].close) == 1: return {"A": 1}
            return {"B": 1} if account.equity > 105 else {"A": 1}
        """
        result = run_portfolio(base.bars, code, {}, base.settings)
        bundle = load_portfolio(BytesIO(export_portfolio(base.bars, code, {}, base.settings, result)))
        grid = capacity_sweep(bundle, {"max_volume_share": [None, .5], "capital": [100]})
        self.assertAlmostEqual(grid.iloc[0].net_return, .32)
        self.assertAlmostEqual(grid.iloc[1].net_return, .02)
        self.assertEqual(grid.iloc[1].limited_symbols, "A")
        self.assertAlmostEqual(grid.iloc[1].fill_rate, .1)
        delayed = run_portfolio(base.bars, EQUAL_WEIGHT, {}, replace(base.settings, execution_delay_sessions=2))
        self.assertEqual(delayed.fills.execution_date.dt.strftime("%Y-%m-%d").tolist(), ["2025-01-06", "2025-01-07"])
        with self.assertRaises(ValueError):
            capacity_sweep(bundle, {"capital": list(range(100))})

    def test_revision_cutoff_includes_only_known_vintages(self):
        data = pd.read_csv(CASES / "observations.csv", dtype=str)
        cutoff = as_of(data, "2025-01-07T09:00:00+09:00")
        close = cutoff[cutoff.field == "close"]
        self.assertEqual(close.loc[close.status == "Available", "value"].tolist(), ["12"])
        self.assertTrue(close.loc[close.status != "Available", "value"].isna().all())
        later = as_of(data, "2025-01-08T00:00:00Z")
        revisions = later[(later.field == "close") & (later.symbol == "A")]
        self.assertEqual(revisions.status.tolist(), ["Earlier revision", "Available"])
        with self.assertRaises(ValueError):
            as_of(data, "2025-01-07 09:00")

    def test_paper_missing_extra_repriced_and_duplicate_intents(self):
        run = example("rotation").result
        paper = run.orders.assign(fill_price=run.orders.id.map(run.fills.set_index("order_id").price))
        self.assertTrue(reconcile(run, paper).difference.eq("Match").all())
        paper.loc[0, "fill_price"] = 10.1
        paper.loc[1, "symbol"] = "C"
        result = reconcile(run, paper)
        self.assertEqual(set(result.difference), {"fill_price", "Match", "Paper-only record", "Missing paper record"})
        with self.assertRaisesRegex(ValueError, "one row"):
            reconcile(run, pd.concat([paper, paper]))

    def test_registry_keeps_failed_trials_and_prospective_evaluation(self):
        with TemporaryDirectory() as folder, redirect_stdout(StringIO()):
            root = Path(folder)
            db = root / "study.sqlite"
            plan = {"hypothesis": "Momentum persists", "baseline": "Buy and hold",
                    "selection_rule": "highest validation net return", "primary_metric": "Net return",
                    "train_end": "2022-03-01", "validation_end": "2022-06-01"}
            (root / "plan.json").write_text(json.dumps(plan))
            main(["study-init", str(db), "--plan", str(root / "plan.json")])
            (root / "grid.json").write_text('{"fast":[100,5]}')
            selection = root / "selected.json"
            main(["select", "--grid", str(root / "grid.json"), "--train-end", plan["train_end"],
                  "--validation-end", plan["validation_end"], "--registry", str(db), "--out", str(selection)])
            main(["evaluate", str(selection), "--registry", str(db), "--out", str(root / "out.zip")])
            events = registry.history(db)
            self.assertEqual([e["kind"] for e in events], ["plan", "sweep_started", "trial", "trial",
                                                           "selection_frozen", "holdout_opened", "test_result"])
            self.assertIn("error", events[2]["payload"])
            with self.assertRaisesRegex(ValueError, "opened"):
                registry.start_sweep(db, plan["train_end"], plan["validation_end"], {})
            self.assertEqual(events[0]["payload"], plan)
