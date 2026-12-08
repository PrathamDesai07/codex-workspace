"""Persist a complete snapshot for each experiment in a local SQLite file."""

from workbench._frame cimport set_column

from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from collections.abc import Iterator
from hashlib import sha256
from io import BytesIO, StringIO
from pathlib import Path
import gzip
import json
import platform
import sqlite3
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np
import pandas as pd

from workbench.engine import ENGINE_VERSION, Result, Settings
from workbench.ledger import LEDGER_TABLE_NAMES, LedgerTables

_source_root = Path(__file__).resolve().parents[1]
_history_root = _source_root if (_source_root / "workbench" / "storage.pyx").is_file() else Path.cwd()
DATABASE = _history_root / ".workbench" / "history.sqlite3"


def runtime_versions() -> dict[str, str]:
    return {"implementation": "cpp17-cpython-v1", "python": platform.python_version(), "numpy": np.__version__, "pandas": pd.__version__}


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
    runtime: dict[str, str] | None = None
    selection: dict | None = None

    @property
    def holdout_index(self) -> int:
        return len(self.bars) - self.settings.holdout_bars

    def manifest(self) -> dict:
        manifest = {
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
        if self.runtime is not None:
            manifest["runtime"] = self.runtime
        if self.selection is not None:
            manifest["selection"] = self.selection
        return manifest

    def tables(self) -> dict[str, pd.DataFrame]:
        tables = {
            "bars": self.bars,
            "equity": self.result.equity,
            "orders": self.result.orders,
            "signals": self.result.signals,
        }
        if self.result.ledger is not None:
            tables.update({name: getattr(self.result.ledger, name) for name in LEDGER_TABLE_NAMES})
        return tables


def experiment(name: str, source: str, data_hash: str, code: str, params: dict,
               settings: Settings, bars: pd.DataFrame, result: Result, *,
               selection: dict | None = None) -> Experiment:
    return Experiment(
        uuid4().hex, datetime.now(timezone.utc).isoformat(timespec="seconds"),
        name, str(bars["symbol"].iloc[0]), source, data_hash, code, params, settings,
        bars, result, ENGINE_VERSION, runtime_versions(), selection,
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
    return restore_experiment(payload["manifest"], payload["code"], payload["tables"])


def restore_experiment(manifest: dict, code: str, csv_tables: dict[str, str]) -> Experiment:
    tables = {}
    date_columns = {
        "orders": ("signal_date", "fill_date"), "order_ledger": ("signal_date", "execution_date"),
        "fills": ("fill_date",),
    }
    column_types = {
        name: {"symbol": str} for name in ("bars", "order_ledger", "fills", "positions")
    }
    column_types["cash"] = {"fill_id": "Int64"}
    for name, csv in csv_tables.items():
        table = pd.read_csv(StringIO(csv), float_precision="round_trip", dtype=column_types.get(name),
                            keep_default_na=False, na_values=[""])
        for date in date_columns.get(name, ("date",)):
            set_column(table, date, pd.to_datetime(table[date]))
        tables[name] = table
    ledger = None
    if "order_ledger" in tables:
        ledger = LedgerTables(**{name: tables[name] for name in LEDGER_TABLE_NAMES})
    return Experiment(
        manifest["id"], manifest["created"], manifest["name"], manifest["symbol"],
        manifest["source"], manifest["data_hash"], code, manifest["parameters"],
        Settings(**manifest["settings"]), tables["bars"],
        Result(tables["equity"], tables["orders"], tables["signals"], ledger),
        manifest["engine_version"], manifest.get("runtime"), manifest.get("selection"),
    )


def bundle_members(run: Experiment) -> dict[str, bytes]:
    return {
        "strategy.py": run.code.encode("utf-8"),
        **{f"{name}.csv": table.to_csv(index=False).encode("utf-8") for name, table in run.tables().items()},
    }


def export(run: Experiment) -> bytes:
    members = bundle_members(run)
    manifest = run.manifest()
    manifest["sha256"] = {name: sha256(content).hexdigest() for name, content in members.items()}
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as bundle:
        bundle.writestr("experiment.json", json.dumps(manifest, indent=2, allow_nan=False))
        for name, content in members.items():
            bundle.writestr(name, content)
    return output.getvalue()
