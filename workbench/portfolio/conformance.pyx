"""Run portable worked examples against independently specified expected ledgers."""

from workbench._frame cimport set_column

import json
from math import isclose
from pathlib import Path

import pandas as pd

from workbench.data import read_csv
from workbench.portfolio.bundles import export_portfolio
from workbench.portfolio.engine import PortfolioSettings, run_portfolio
from workbench.portfolio.venue import venue_report

_package = Path(__file__).resolve().parents[1]
CASES = _package / "assets" / "conformance"
if not CASES.is_dir():
    CASES = _package.parent / "conformance"


def run_case(name):
    cases = json.loads((CASES / "cases.json").read_text())
    case = cases[name]
    bars = read_csv((CASES / "bars.csv").read_bytes(), "conformance").bars
    dates = bars.date.drop_duplicates().dt.strftime("%Y-%m-%d")
    params = {"targets": dict(zip(dates, case["targets"], strict=True))}
    settings = PortfolioSettings(100, "USD", **case["settings"])
    code = (CASES / "strategy.py").read_text()
    result = run_portfolio(bars, code, params, settings)
    actual = {"equity": result.equity.equity.tolist(), "cash": result.equity.cash.tolist()}
    for name_, table, columns in (
        ("orders", result.orders, ["symbol", "status"]),
        ("fills", result.fills, ["execution_date", "symbol", "side", "quantity", "price"]),
        ("marks", result.positions, ["date", "symbol", "quantity", "price", "marked_on"]),
    ):
        set_column(actual, name_, [[v.date().isoformat() if isinstance(v, pd.Timestamp) else v for v in row]
                         for row in table[columns].itertuples(index=False, name=None)])
    mismatches = {field: {"expected": case[field], "actual": value} for field, value in actual.items()
                  if not _matches(case[field], value)}
    return mismatches, export_portfolio(bars, code, params, settings, result)


def run_venue_case():
    plan = json.loads((CASES.parent / "examples" / "tokyo-new-york.json").read_text())
    expected = json.loads((CASES / "tokyo-new-york-expected.json").read_text())
    report = venue_report(plan)
    events = report["timeline"]
    conversions = [row for row in events if row["event"] == "conversion"]
    settlements = [row for row in events if row["event"] == "settlement"]
    last = report["accounts"][-1]
    actual = {
        "orders": [[r["order_id"], r["event"]] for r in events if r["event"] in {"fill", "rejected"}],
        "settled_at": settlements[0]["at"] if len(settlements) == 1 else None,
        "converted_usd": float(conversions[0]["paid"]) if len(conversions) == 1 else None,
        "received_jpy": float(conversions[0]["received"]) if len(conversions) == 1 else None,
        "ending_usd_cash": float(last["settled_cash"]["USD"]),
        "ending_shares": float(last["positions"].get("XTKS:B", {}).get("quantity", 0)),
        "ending_equity": float(last["equity"]) if last["equity"] is not None else None,
        "joint_shock_pnl": float(report["stress"]["pnl"]),
    }
    return {key: {"expected": value, "actual": actual[key]} for key, value in expected.items()
            if actual[key] is None or not _matches(value, actual[key])}


def _matches(expected, actual):
    if isinstance(expected, list):
        return len(expected) == len(actual) and all(_matches(a, b) for a, b in zip(expected, actual))
    if isinstance(expected, (int, float)):
        return isclose(expected, actual, rel_tol=1e-10, abs_tol=1e-10)
    return expected == actual
