"""Portable portfolios with checksummed inputs and replayable result tables."""

from workbench._frame cimport set_column

from dataclasses import asdict, dataclass
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pandas as pd

from workbench.data import read_csv
from workbench.portfolio.engine import PORTFOLIO_ENGINE_VERSION, PortfolioResult, PortfolioSettings, run_portfolio
from workbench.storage import runtime_versions


FORMAT_VERSION = 2
INPUT_FILES = ("bars.csv", "strategy.py", "settings.json", "parameters.json")
OUTPUT_FILES = ("equity.csv", "orders.csv", "fills.csv", "positions.csv")


def json_bytes(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, indent=2, allow_nan=False).encode("utf-8")


def result_files(result: PortfolioResult) -> dict[str, bytes]:
    return {f"{name}.csv": table.to_csv(index=False).encode("utf-8") for name, table in result.tables().items()}


def checksums(files: dict[str, bytes]) -> dict[str, str]:
    return {name: sha256(content).hexdigest() for name, content in files.items()}


def export_portfolio(bars: pd.DataFrame, code: str, params: dict, settings: PortfolioSettings,
                     result: PortfolioResult) -> bytes:
    files = {
        "bars.csv": bars.to_csv(index=False).encode("utf-8"),
        "strategy.py": code.encode("utf-8"),
        "settings.json": json_bytes(asdict(settings)),
        "parameters.json": json_bytes(params),
        **result_files(result),
    }
    manifest = {
        "format_version": FORMAT_VERSION,
        "engine_version": PORTFOLIO_ENGINE_VERSION,
        "runtime": runtime_versions(),
        "sha256": checksums(files),
    }
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as bundle:
        bundle.writestr("portfolio.json", json_bytes(manifest))
        for name, content in files.items():
            bundle.writestr(name, content)
    return output.getvalue()


@dataclass
class PortfolioBundle:
    manifest: dict
    files: dict[str, bytes]
    bars: pd.DataFrame
    settings: PortfolioSettings
    result: PortfolioResult


def load_portfolio(source) -> PortfolioBundle:
    """Read and verify saved records without executing the strategy."""
    with ZipFile(source) as archive:
        names = archive.namelist()
        manifest = json.loads(archive.read("portfolio.json"))
        if not isinstance(manifest, dict):
            raise ValueError("Invalid portfolio manifest.")
        version = manifest.get("format_version")
        if version not in (1, FORMAT_VERSION):
            raise ValueError("Unsupported portfolio bundle format.")
        optional = ("forecasts.csv",) if version == 2 and "forecasts.csv" in names else ()
        members = (*INPUT_FILES, *OUTPUT_FILES, *optional)
        if len(names) != len(set(names)):
            raise ValueError("Duplicate portfolio bundle member.")
        files = {name: archive.read(name) for name in members}
    if manifest.get("sha256") != checksums(files):
        raise ValueError("Portfolio bundle contents do not match the recorded checksums.")
    bars = read_csv(files["bars.csv"], "portfolio bundle", float_precision="round_trip").bars
    settings = PortfolioSettings(**json.loads(files["settings.json"]))
    tables = {}
    for name in (*OUTPUT_FILES, *optional):
        table = pd.read_csv(BytesIO(files[name]), keep_default_na=False, dtype={"symbol": str},
                            float_precision="round_trip")
        for column in ("date", "execution_date", "signal_date", "marked_on"):
            if column in table:
                set_column(table, column, pd.to_datetime(table[column]))
        for column in ("requested_quantity", "filled_quantity"):
            if column in table:
                set_column(table, column, pd.to_numeric(table[column]))
        tables[name[:-4]] = table
    return PortfolioBundle(manifest, files, bars, settings, PortfolioResult(**tables))


def replay_portfolio(path: Path) -> list[str]:
    bundle = load_portfolio(path)
    return replay_differences(bundle)


def replay_differences(bundle: PortfolioBundle) -> list[str]:
    if bundle.manifest.get("engine_version") not in ("1", "2", PORTFOLIO_ENGINE_VERSION):
        raise ValueError("Replay needs a compatible portfolio engine.")
    files = bundle.files
    result = run_portfolio(bundle.bars, files["strategy.py"].decode(), json.loads(files["parameters.json"]),
                           bundle.settings)
    expected = set(OUTPUT_FILES) | ({"forecasts.csv"} if "forecasts.csv" in files else set())
    actual = result_files(result)
    return sorted(name for name in expected | actual.keys() if files.get(name) != actual.get(name))
