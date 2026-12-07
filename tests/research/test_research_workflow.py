import contextlib
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

from workbench.cli import main
from workbench.experiment import replay
from workbench.research.comparison import compare

BARS = """date,symbol,open,high,low,close,volume
2025-01-02,ABC,100,100,100,100,1000
2025-01-03,ABC,100,100,100,100,1000
2025-01-06,ABC,100,120,100,120,1000
2025-01-07,ABC,120,140,120,140,1000
2025-01-08,ABC,140,140,90,90,1000
2025-01-09,ABC,90,90,80,80,1000
"""

STRATEGY = """
def on_bar(history, params):
    if params["allocation"] == 0 and str(history.date[-1])[:10] >= "2025-01-08":
        raise ValueError("The losing candidate reached the final test")
    return params["allocation"], {"Seen close": history.close[-1]}
"""


class ResearchWorkflowTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.bars = self.root / "bars.csv"
        self.bars.write_text(BARS, encoding="utf-8")
        self.strategy = self.root / "strategy.py"
        self.strategy.write_text(STRATEGY, encoding="utf-8")
        self.grid = self.root / "grid.json"
        self.grid.write_text('{"allocation": [0, 1]}', encoding="utf-8")

    def command(self, *args):
        output = StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(main([str(arg) for arg in args]), 0)
        return json.loads(output.getvalue())

    def select(self):
        path = self.root / "selection.json"
        report = self.command(
            "select", "--csv", self.bars, "--strategy", self.strategy, "--grid", self.grid,
            "--train-end", "2025-01-03", "--validation-end", "2025-01-07",
            "--fee-bps", "0", "--slippage-bps", "0", "--out", path,
        )
        return path, report

    def test_validation_selects_before_test_and_evaluates_only_the_winner(self):
        selection, report = self.select()
        self.assertEqual(report["selected_trial"], 2)
        self.assertAlmostEqual(report["winner"]["validation"]["Net return"], 0.4)

        frozen = json.loads(selection.read_text(encoding="utf-8"))
        self.assertEqual(frozen["windows"]["test_start"], "2025-01-08")
        self.assertTrue(all("validation" in result for result in frozen["trials"]))

        bundle = self.root / "test.zip"
        evaluated = self.command("evaluate", selection, "--csv", self.bars, "--out", bundle)
        self.assertAlmostEqual(evaluated["test"]["Net return"], 80 / 140 - 1)
        run, differences = replay(bundle)
        self.assertEqual(differences, [])
        self.assertEqual(run.params, {"allocation": 1})
        self.assertEqual(run.selection["selected_trial"], 2)
        evidence = compare(run, run).summary["evidence"]
        self.assertEqual(evidence["recorded_trials"], 2)
        self.assertEqual(evidence["failed_trials"], 0)
        self.assertEqual(evidence["frozen_selection_sha256"], frozen["sha256"])
        self.assertEqual(evidence["selection_windows"], frozen["windows"])

    def test_evaluation_rejects_changed_bars(self):
        selection, _ = self.select()
        self.bars.write_text(BARS.replace("90,90,80,80", "90,90,79,79"), encoding="utf-8")
        bundle = self.root / "test.zip"
        with contextlib.redirect_stderr(StringIO()) as error, self.assertRaises(SystemExit) as exited:
            main(["evaluate", str(selection), "--csv", str(self.bars), "--out", str(bundle)])
        self.assertEqual(exited.exception.code, 2)
        self.assertIn("selected bars differ", error.getvalue())
        self.assertFalse(bundle.exists())

    def test_evaluation_rejects_an_edited_selection(self):
        path, _ = self.select()
        selection = json.loads(path.read_text(encoding="utf-8"))
        selection["selected_trial"] = 1
        path.write_text(json.dumps(selection), encoding="utf-8")
        bundle = self.root / "test.zip"
        with contextlib.redirect_stderr(StringIO()) as error, self.assertRaises(SystemExit) as exited:
            main(["evaluate", str(path), "--csv", str(self.bars), "--out", str(bundle)])
        self.assertEqual(exited.exception.code, 2)
        self.assertIn("differs from the frozen configuration", error.getvalue())
        self.assertFalse(bundle.exists())

    def test_replay_supports_old_exports_and_detects_changed_results(self):
        bundle = self.root / "current.zip"
        params = self.root / "params.json"
        params.write_text('{"allocation": 1}', encoding="utf-8")
        self.command(
            "run", "--csv", self.bars, "--strategy", self.strategy, "--params", params,
            "--out", bundle,
        )
        with ZipFile(bundle) as source:
            members = {name: source.read(name) for name in source.namelist()}
        old_bundle = self.root / "old.zip"
        old_manifest = json.loads(members["experiment.json"])
        del old_manifest["sha256"]
        del old_manifest["runtime"]
        old_manifest["engine_version"] = "1"
        del old_manifest["settings"]["max_volume_share"]
        with ZipFile(old_bundle, "w") as legacy:
            legacy.writestr("experiment.json", json.dumps(old_manifest))
            for name in ("strategy.py", "bars.csv", "equity.csv", "orders.csv", "signals.csv"):
                legacy.writestr(name, members[name])
        self.assertTrue(self.command("replay", old_bundle)["matches"])

        altered_bundle = self.root / "altered.zip"
        with ZipFile(altered_bundle, "w") as altered:
            for name, contents in members.items():
                altered.writestr(name, b"changed" if name == "equity.csv" else contents)
        with self.assertRaisesRegex(ValueError, "checksums"):
            replay(altered_bundle)
