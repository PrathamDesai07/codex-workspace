"""Portable portfolios with checksummed inputs and replayable result tables."""

from dataclasses import asdict
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pandas as pd

from workbench.data import read_csv
from workbench.portfolio import PORTFOLIO_ENGINE_VERSION, PortfolioResult, PortfolioSettings, run_portfolio
from workbench.storage import runtime_versions


FORMAT_VERSION = 1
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


def replay_portfolio(path: Path) -> list[str]:
    with ZipFile(path) as bundle:
        manifest = json.loads(bundle.read("portfolio.json"))
        if manifest.get("format_version") != FORMAT_VERSION:
            raise ValueError("Unsupported portfolio bundle format.")
        if manifest.get("engine_version") != PORTFOLIO_ENGINE_VERSION:
            raise ValueError("Replay needs the portfolio engine version recorded in the bundle.")
        files = {name: bundle.read(name) for name in (*INPUT_FILES, *OUTPUT_FILES)}
    if manifest.get("sha256") != checksums(files):
        raise ValueError("Portfolio bundle contents do not match the recorded checksums.")
    bars = read_csv(files["bars.csv"], path.name, float_precision="round_trip").bars
    params = json.loads(files["parameters.json"])
    settings = PortfolioSettings(**json.loads(files["settings.json"]))
    result = run_portfolio(bars, files["strategy.py"].decode("utf-8"), params, settings)
    return [name for name, content in result_files(result).items() if files[name] != content]
