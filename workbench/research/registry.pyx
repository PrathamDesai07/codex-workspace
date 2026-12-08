"""Local SQLite research registry. One preregistered question per database."""

from contextlib import closing
from datetime import date, datetime, timezone
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from workbench.research.study import OBJECTIVE


def initialize(path: Path, plan: dict) -> None:
    if not isinstance(plan, dict):
        raise ValueError("Supply the study plan as a JSON object.")
    for key in ("hypothesis", "baseline", "primary_metric", "selection_rule", "train_end", "validation_end"):
        if not isinstance(plan.get(key), str) or not plan[key].strip():
            raise ValueError(f"Provide a nonempty study plan field {key}.")
    if plan["primary_metric"] != OBJECTIVE or plan["selection_rule"] != "highest validation net return":
        raise ValueError("This selector supports Net return and the rule 'highest validation net return'.")
    if date.fromisoformat(plan["train_end"]) >= date.fromisoformat(plan["validation_end"]):
        raise ValueError("Training must end before validation.")
    with path.open("xb"):
        pass
    try:
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE events (id INTEGER PRIMARY KEY, at TEXT, kind TEXT, payload TEXT)")
            _append(db, "plan", plan)
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def _connect(path, mode):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=" + mode, uri=True, timeout=15)


def _append(db, kind, payload):
    db.execute("INSERT INTO events(at,kind,payload) VALUES(?,?,?)",
               (datetime.now(timezone.utc).isoformat(), kind, json.dumps(payload, allow_nan=False)))


def append(path, kind, payload):
    with closing(_connect(path, "rw")) as db, db:
        _append(db, kind, payload)


def record_trial(path, sweep, number, result):
    append(path, "trial", {"sweep": sweep, "trial": number, **result})


def history(path):
    with closing(_connect(path, "ro")) as db:
        return [{"id": i, "at": at, "kind": kind, "payload": json.loads(value)}
                for i, at, kind, value in db.execute("SELECT * FROM events ORDER BY id")]


def start_sweep(path, train_end, validation_end, details):
    with closing(_connect(path, "rw")) as db, db:
        db.execute("BEGIN IMMEDIATE")
        plan = json.loads(db.execute("SELECT payload FROM events WHERE kind='plan'").fetchone()[0])
        if (train_end, validation_end) != (plan["train_end"], plan["validation_end"]):
            raise ValueError("Selection splits differ from the registered plan.")
        if db.execute("SELECT 1 FROM events WHERE kind='holdout_opened'").fetchone():
            raise ValueError("The holdout for this plan has already been opened. Register a new study.")
        sweep = uuid4().hex
        _append(db, "sweep_started", {**details, "sweep": sweep})
        return sweep


def freeze(path, sweep, fingerprint):
    with closing(_connect(path, "rw")) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM events WHERE kind='holdout_opened'").fetchone():
            raise ValueError("The holdout was opened during selection.")
        _append(db, "selection_frozen", {"sweep": sweep, "sha256": fingerprint})


def open_holdout(path, fingerprint):
    with closing(_connect(path, "rw")) as db, db:
        db.execute("BEGIN IMMEDIATE")
        frozen = db.execute("SELECT payload FROM events WHERE kind='selection_frozen' ORDER BY id DESC LIMIT 1").fetchone()
        if not frozen or json.loads(frozen[0])["sha256"] != fingerprint:
            raise ValueError("This selection differs from the latest registered frozen candidate.")
        _append(db, "holdout_opened", {"sha256": fingerprint})
