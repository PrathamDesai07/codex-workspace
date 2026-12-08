"""Replay two saved strategies across shared daily execution assumptions."""

from workbench._frame cimport set_column

from dataclasses import dataclass, replace
from io import BytesIO
from itertools import product
import json
from math import isfinite, prod
from zipfile import ZIP_DEFLATED, ZipFile

import pandas as pd

from workbench.engine import ENGINE_VERSION, run_backtest
from workbench.research.comparison import describe_run, matched_bars, orders_in_window, run_warnings, window_result
from workbench.research.study import bars_fingerprint
from workbench.storage import Experiment, runtime_versions


GRID_FIELDS = ("fee_bps", "slippage_bps", "max_volume_share", "execution_delay_sessions")
MAX_SCENARIOS = 32


@dataclass(frozen=True)
class ScenarioReport:
    manifest: dict
    scenarios: pd.DataFrame
    daily: pd.DataFrame
    orders: pd.DataFrame
    fills: pd.DataFrame


def parse_grid(grid: dict) -> list[dict]:
    if not isinstance(grid, dict) or set(grid) != set(GRID_FIELDS):
        raise ValueError(f"Provide a grid with these fields: {', '.join(GRID_FIELDS)}.")
    for field in GRID_FIELDS:
        values = grid[field]
        if not isinstance(values, list) or not values:
            raise ValueError(f"{field} must be a nonempty list.")
        for value in values:
            if field == "execution_delay_sessions":
                valid = type(value) is int and value >= 1
            elif field == "max_volume_share" and value is None:
                valid = True
            else:
                limit = 1 if field == "max_volume_share" else 1_000
                valid = type(value) in (int, float) and 0 <= value <= limit and isfinite(value)
            if not valid:
                raise ValueError(f"Invalid value for {field}: {value!r}.")
        if len(set(values)) != len(values):
            raise ValueError(f"Use distinct values for {field}.")
    if prod(len(values) for values in grid.values()) > MAX_SCENARIOS:
        raise ValueError(f"Use at most {MAX_SCENARIOS} combinations per grid.")
    return [dict(zip(GRID_FIELDS, values, strict=True))
            for values in product(*(grid[field] for field in GRID_FIELDS))]


def run_scenarios(candidate: Experiment, baseline: Experiment, grid: dict,
                  *, window: str = "holdout") -> ScenarioReport:
    cases = parse_grid(grid)
    if window not in {"holdout", "full"}:
        raise ValueError("Choose the holdout or full evaluation window.")
    bars = matched_bars(candidate, baseline, window)
    dates = pd.DatetimeIndex(bars["date"], name="date")
    runs = {"candidate": candidate, "baseline": baseline}
    inputs = {role: describe_run(run) for role, run in runs.items()}
    saved = {role: window_result(run, dates)[1] for role, run in runs.items()}
    manifest = {
        "version": 1,
        "engine_version": ENGINE_VERSION,
        "runtime": runtime_versions(),
        "inputs": inputs,
        "warnings": run_warnings(inputs["candidate"], inputs["baseline"]),
        "grid": grid,
        "window": {
            "kind": window,
            "start": dates[0].date().isoformat(),
            "end": dates[-1].date().isoformat(),
            "sessions": len(dates),
            "bars_sha256": bars_fingerprint(bars),
        },
        "saved_return_difference": saved["candidate"]["net_return"] - saved["baseline"]["net_return"],
    }
    rows, daily_tables, order_tables, fill_tables = [], [], [], []
    signals = {}
    for scenario_id, overrides in enumerate(cases, 1):
        row = {"scenario_id": scenario_id, **overrides}
        daily = {}
        for role, run in runs.items():
            settings = replace(run.settings, **overrides)
            try:
                result = run_backtest(run.bars, run.code, run.params, settings, signal_table=signals.get(role))
            except (ValueError, SyntaxError, SystemExit) as error:
                raise ValueError(f"Scenario {scenario_id}, {role}: {error}") from error
            signals[role] = result.signals
            reexecuted = replace(run, settings=settings, result=result)
            daily[role], metrics = window_result(reexecuted, dates)
            set_column(daily[role], "exposure", result.equity.set_index("date")["exposure"].reindex(dates))
            wealth = (1 + daily[role]["return"]).cumprod()
            metrics["max_drawdown"] = (wealth / wealth.cummax().clip(lower=1) - 1).min()

            ledger = result.ledger
            orders = orders_in_window(reexecuted, dates).astype({
                "requested_quantity": "float64", "remaining_quantity": "float64", "volume_limit": "float64",
                "execution_date": "datetime64[ns]",
            })
            fills = ledger.fills.loc[ledger.fills["fill_date"].isin(dates)]
            requested = orders["requested_quantity"].sum()
            metrics["quantity_fill_rate"] = fills["quantity"].sum() / requested if requested else None
            row.update({f"{role}_{metric}": value for metric, value in metrics.items()})
            order_tables.append(orders.assign(scenario_id=scenario_id, role=role))
            fill_tables.append(fills.astype({"realized_pnl": "float64"}).assign(scenario_id=scenario_id, role=role))
        paired = pd.concat([table.add_prefix(f"{role}_") for role, table in daily.items()], axis=1)
        set_column(paired, "return_difference", paired["candidate_return"] - paired["baseline_return"])
        set_column(paired, "cumulative_return_difference", paired["candidate_cumulative_return"] - paired["baseline_cumulative_return"])
        daily_tables.append(paired.reset_index().assign(scenario_id=scenario_id))
        row["cumulative_return_difference"] = row["candidate_net_return"] - row["baseline_net_return"]
        rows.append(row)
    orders = pd.concat([table for table in order_tables if not table.empty] or order_tables[:1], ignore_index=True)
    fills = pd.concat([table for table in fill_tables if not table.empty] or fill_tables[:1], ignore_index=True)
    return ScenarioReport(manifest, pd.DataFrame(rows), pd.concat(daily_tables, ignore_index=True), orders, fills)


def export_scenarios(report: ScenarioReport) -> bytes:
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as bundle:
        bundle.writestr("scenario_manifest.json", json.dumps(report.manifest, indent=2, allow_nan=False))
        for name in ("scenarios", "daily", "orders", "fills"):
            bundle.writestr(f"{name}.csv", getattr(report, name).to_csv(index=False))
    return output.getvalue()
