"""Run a strategy and verify portable backtest exports."""

from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZipFile

import pandas as pd

from workbench.data import Dataset, read_csv
from workbench.engine import Settings, run_backtest
from workbench.ledger import LEDGER_TABLE_NAMES
from workbench.storage import Experiment, bundle_members, experiment, restore_experiment

DEFAULT_CAPITAL = 100_000.0
DEFAULT_FEE_BPS = 2.0
DEFAULT_SLIPPAGE_BPS = 5.0
DEFAULT_HOLDOUT_SHARE = 25
BUNDLE_FILES = ("strategy.py", "bars.csv", "equity.csv", "orders.csv", "signals.csv")
LEDGER_FILES = tuple(f"{name}.csv" for name in LEDGER_TABLE_NAMES)


def execute(name: str, dataset: Dataset, bars: pd.DataFrame, code: str, params: dict,
            settings: Settings, *, selection: dict | None = None) -> Experiment:
    result = run_backtest(bars, code, params, settings)
    return experiment(name, dataset.source, dataset.sha256, code, params, settings,
                      bars, result, selection=selection)


def read_bundle(path: Path) -> tuple[dict, dict[str, bytes]]:
    with ZipFile(path) as bundle:
        manifest = json.loads(bundle.read("experiment.json"))
        present = set(LEDGER_FILES).intersection(bundle.namelist())
        if present and len(present) != len(LEDGER_FILES):
            raise ValueError("The bundle has an incomplete execution ledger.")
        filenames = (*BUNDLE_FILES, *LEDGER_FILES) if present else BUNDLE_FILES
        saved = {name: bundle.read(name) for name in filenames}
    if "sha256" in manifest:
        hashes = {name: sha256(content).hexdigest() for name, content in saved.items()}
        if manifest["sha256"] != hashes:
            raise ValueError("Bundle contents do not match the recorded checksums.")
    return manifest, saved


def load_bundle(path: Path) -> Experiment:
    manifest, saved = read_bundle(path)
    tables = {name.removesuffix(".csv"): content.decode("utf-8")
              for name, content in saved.items() if name.endswith(".csv")}
    return restore_experiment(manifest, saved["strategy.py"].decode("utf-8"), tables)


def replay(path: Path) -> tuple[Experiment, list[str]]:
    manifest, saved = read_bundle(path)
    loaded = read_csv(saved["bars.csv"], manifest["source"], float_precision="round_trip")
    dataset = Dataset(loaded.bars, loaded.source, manifest["data_hash"])
    run = execute(
        manifest["name"], dataset, dataset.bars, saved["strategy.py"].decode("utf-8"),
        manifest["parameters"], Settings(**manifest["settings"]), selection=manifest.get("selection"),
    )
    current = bundle_members(run)
    differences = [name for name, content in saved.items() if current[name] != content]
    return run, differences
