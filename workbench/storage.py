"""Persist a complete snapshot for each experiment in a local SQLite file."""

from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from collections.abc import Iterator
from io import BytesIO, StringIO
from pathlib import Path
import gzip
import json
import sqlite3
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

import pandas as pd

from workbench.engine import ENGINE_VERSION, Result, Settings

DATABASE = Path(__file__).resolve().parents[1] / ".workbench" / "history.sqlite3"


@dataclass(frozen=True)
class Experiment:
    id: str
    created: str
    name: str
    symbol: str
    source: str
    data_hash: str
    code: str
    params: dict
    settings: Settings
    bars: pd.DataFrame
    result: Result
    engine_version: str

    @property
    def holdout_index(self) -> int:
        return len(self.bars) - self.settings.holdout_bars

    def manifest(self) -> dict:
        return {
            "id": self.id,
            "created": self.created,
            "name": self.name,
            "symbol": self.symbol,
            "source": self.source,
            "data_hash": self.data_hash,
            "engine_version": self.engine_version,
            "parameters": self.params,
            "settings": asdict(self.settings),
        }

    def tables(self) -> dict[str, pd.DataFrame]:
        return {
            "bars": self.bars,
            "equity": self.result.equity,
            "orders": self.result.orders,
            "signals": self.result.signals,
        }


def experiment(name: str, source: str, data_hash: str, code: str, params: dict,
               settings: Settings, bars: pd.DataFrame, result: Result) -> Experiment:
    return Experiment(
        uuid4().hex, datetime.now(timezone.utc).isoformat(timespec="seconds"),
        name, str(bars["symbol"].iloc[0]), source, data_hash, code, params, settings,
        bars, result, ENGINE_VERSION,
    )


@contextmanager
def connect(path: Path) -> Iterator[sqlite3.Connection]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=15)) as connection, connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY, created TEXT NOT NULL, name TEXT NOT NULL,
                symbol TEXT NOT NULL, snapshot BLOB NOT NULL
            )
        """)
        yield connection


def save(run: Experiment, path: Path = DATABASE) -> None:
    payload = {
        "manifest": run.manifest(),
        "code": run.code,
        "tables": {name: table.to_csv(index=False) for name, table in run.tables().items()},
    }
    with connect(path) as connection:
        connection.execute(
            "INSERT INTO runs VALUES (?, ?, ?, ?, ?)",
            (run.id, run.created, run.name, run.symbol, gzip.compress(json.dumps(payload).encode())),
        )


def list_runs(path: Path = DATABASE) -> dict[str, str]:
    with connect(path) as connection:
        rows = connection.execute(
            "SELECT id, created, name, symbol FROM runs ORDER BY created DESC, rowid DESC"
        ).fetchall()
    return {
        run_id: f"{name} · {symbol} · {created[:10]} · {run_id[:6]}"
        for run_id, created, name, symbol in rows
    }


def load(run_id: str, path: Path = DATABASE) -> Experiment:
    with connect(path) as connection:
        row = connection.execute("SELECT snapshot FROM runs WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        raise ValueError("The selected experiment no longer exists.")
    payload = json.loads(gzip.decompress(row[0]))
    manifest = payload["manifest"]
    tables = {}
    for name, csv in payload["tables"].items():
        dates = ["signal_date", "fill_date"] if name == "orders" else ["date"]
        types = {"symbol": str} if name == "bars" else None
        table = pd.read_csv(StringIO(csv), float_precision="round_trip", dtype=types,
                            keep_default_na=False, na_values=[""])
        for date in dates:
            table[date] = pd.to_datetime(table[date])
        tables[name] = table
    return Experiment(
        manifest["id"], manifest["created"], manifest["name"], manifest["symbol"],
        manifest["source"], manifest["data_hash"], payload["code"], manifest["parameters"],
        Settings(**manifest["settings"]), tables["bars"],
        Result(tables["equity"], tables["orders"], tables["signals"]),
        manifest["engine_version"],
    )


def export(run: Experiment) -> bytes:
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as bundle:
        bundle.writestr("experiment.json", json.dumps(run.manifest(), indent=2))
        bundle.writestr("strategy.py", run.code)
        for name, table in run.tables().items():
            bundle.writestr(f"{name}.csv", table.to_csv(index=False))
    return output.getvalue()
