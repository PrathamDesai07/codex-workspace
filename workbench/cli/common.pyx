"""Shared command-line argument and file handling."""

import argparse
from datetime import date
import json
from pathlib import Path


def read_object(path: Path) -> dict:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{path} must contain a JSON object.")
    json.dumps(value, allow_nan=False)
    return value


def write_output(path: Path, content: bytes) -> None:
    with path.open("xb") as output:
        try:
            output.write(content)
            output.flush()
        except BaseException:
            output.close()
            path.unlink(missing_ok=True)
            raise


def iso_date(value: str) -> str:
    try:
        parsed = date.fromisoformat(value).isoformat()
    except ValueError:
        parsed = None
    if parsed != value:
        raise argparse.ArgumentTypeError("Use YYYY-MM-DD.")
    return parsed
