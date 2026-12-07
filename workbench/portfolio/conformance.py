"""Run portable worked examples against independently specified expected ledgers."""

import json
from math import isclose
from pathlib import Path

import pandas as pd

from workbench.data import read_csv
from workbench.portfolio.bundles import export_portfolio
from workbench.portfolio.engine import PortfolioSettings, run_portfolio

CASES = Path(__file__).resolve().parents[2] / "conformance"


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
        actual[name_] = [[v.date().isoformat() if isinstance(v, pd.Timestamp) else v for v in row]
                         for row in table[columns].itertuples(index=False, name=None)]
    mismatches = {field: {"expected": case[field], "actual": value} for field, value in actual.items()
                  if not _matches(case[field], value)}
    return mismatches, export_portfolio(bars, code, params, settings, result)


def _matches(expected, actual):
    if isinstance(expected, list):
        return len(expected) == len(actual) and all(_matches(a, b) for a, b in zip(expected, actual))
    if isinstance(expected, (int, float)):
        return isclose(expected, actual, rel_tol=1e-10, abs_tol=1e-10)
    return expected == actual
