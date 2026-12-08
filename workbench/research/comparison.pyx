"""Compare two independently simulated policies on identical market sessions."""

from workbench._frame cimport set_column

from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from io import BytesIO
import json
from math import ceil, isfinite
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np
import pandas as pd

from workbench.engine import ENGINE_VERSION, run_backtest
from workbench.research.study import bars_fingerprint
from workbench.storage import Experiment, bundle_members, runtime_versions


@dataclass(frozen=True)
class ComparisonSettings:
    window: str = "holdout"
    block_size: int = 5
    resamples: int = 2000
    seed: int = 42
    top_sessions: int = 5
    extra_fee_bps: float = 0.0


@dataclass(frozen=True)
class Comparison:
    summary: dict
    daily: pd.DataFrame


def matched_bars(candidate: Experiment, baseline: Experiment, window: str) -> pd.DataFrame:
    if candidate.symbol != baseline.symbol:
        raise ValueError("Select runs for the same symbol.")
    start_dates = [
        run.bars["date"].iloc[run.holdout_index if window == "holdout" else 0]
        for run in (candidate, baseline)
    ]
    start, end = max(start_dates), min(run.bars["date"].iloc[-1] for run in (candidate, baseline))
    if start > end:
        raise ValueError("The requested evaluation windows do not overlap.")

    left, right = [
        run.bars.loc[run.bars["date"].between(start, end)]
        for run in (candidate, baseline)
    ]
    if left.empty or bars_fingerprint(left) != bars_fingerprint(right):
        raise ValueError("The evaluation windows contain different sessions or market bars.")
    return left


def describe_run(run: Experiment) -> dict:
    dates = run.bars["date"]
    return {
        "run_id": run.id,
        "name": run.name,
        "symbol": run.symbol,
        "source_data_sha256": run.data_hash,
        "first_session": dates.iloc[0].date().isoformat(),
        "last_session": dates.iloc[-1].date().isoformat(),
        "holdout_start": dates.iloc[run.holdout_index].date().isoformat(),
        "engine_version": run.engine_version,
        "execution": asdict(run.settings),
        "file_sha256": {
            name: sha256(content).hexdigest() for name, content in bundle_members(run).items()
        },
    }


def run_warnings(candidate: dict, baseline: dict) -> list[str]:
    warnings = []
    if candidate["source_data_sha256"] != baseline["source_data_sha256"]:
        warnings.append("Source dataset fingerprints differ. Market bars match inside the evaluation window.")
    if candidate["file_sha256"]["bars.csv"] != baseline["file_sha256"]["bars.csv"]:
        warnings.append("The runs use different full input histories. Positions entering the matched window may reflect different histories.")
    if candidate["holdout_start"] != baseline["holdout_start"]:
        warnings.append("Holdout starts differ. A holdout comparison uses the intersection of the two holdouts.")
    if candidate["engine_version"] != baseline["engine_version"]:
        warnings.append("Engine versions differ.")
    changed = [name for name in ("capital", "fee_bps", "slippage_bps", "max_volume_share",
                                "execution_delay_sessions")
               if candidate["execution"][name] != baseline["execution"][name]]
    if changed:
        warnings.append("Execution settings differ for " + ", ".join(changed) + ". Their effects are included in the comparison.")
    return warnings


def orders_in_window(run: Experiment, dates: pd.DatetimeIndex) -> pd.DataFrame:
    ledger = run.result.ledger
    orders = run.result.orders if ledger is None else ledger.order_ledger
    execution = pd.to_datetime(orders["fill_date" if ledger is None else "execution_date"])
    event_date = execution.fillna(pd.to_datetime(orders["signal_date"]))
    return orders.loc[event_date.isin(dates)]


def window_result(run: Experiment, dates: pd.DatetimeIndex) -> tuple[pd.DataFrame, dict]:
    equity = run.result.equity.set_index("date")["equity"]
    current = equity.reindex(dates)
    previous = equity.shift(1, fill_value=run.settings.capital).reindex(dates)
    if not np.isfinite(current).all() or not np.isfinite(previous).all() or (previous <= 0).any():
        raise ValueError("The matched window requires finite equity and positive prior-session equity.")

    ledger = run.result.ledger
    fills = run.result.orders if ledger is None else ledger.fills
    fills = fills.loc[fills["fill_date"].isin(dates)]
    statuses = orders_in_window(run, dates)["status"].value_counts()

    daily = pd.DataFrame({
        "return": current / previous - 1,
        "cumulative_return": current / previous.iloc[0] - 1,
        "net_pnl": current - previous,
    })
    daily_costs = fills.groupby("fill_date")[["fee", "slippage"]].sum().astype(float)
    daily = daily.join(daily_costs).fillna({"fee": 0.0, "slippage": 0.0})
    fees, slippage = float(fills["fee"].sum()), float(fills["slippage"].sum())
    notional = float((fills["quantity"] * fills["fill_price"]).abs().sum())
    net_pnl = float(current.iloc[-1] - previous.iloc[0])
    return daily, {
        "net_return": float(daily["cumulative_return"].iloc[-1]),
        "net_pnl": net_pnl,
        "pnl_before_recorded_costs": net_pnl + fees + slippage,
        "fees": fees,
        "slippage": slippage,
        "filled_notional": notional,
        "fixed_fill_extra_break_even_bps": max(0.0, net_pnl) / notional * 10_000 if notional else None,
        "fills": len(fills),
        "partial_orders": int(statuses.get("Partially filled", 0)),
        "rejected_orders": int(statuses.get("Rejected", 0)),
        "unfilled_orders": int(statuses.get("Unfilled", 0)),
    }


def bootstrap_mean(values: np.ndarray, settings: ComparisonSettings) -> tuple[int, list[float] | None]:
    size = len(values)
    if size < 2:
        return 1, None
    length = min(settings.block_size, size // 2)
    offsets = np.arange(length)
    blocks = ceil(size / length)
    rng = np.random.default_rng(settings.seed)
    means = np.empty(settings.resamples)
    for trial in range(settings.resamples):
        starts = rng.integers(0, size, size=blocks)
        indices = (starts[:, None] + offsets) % size
        means[trial] = values[indices.ravel()[:size]].mean()
    return length, np.quantile(means, [0.025, 0.975]).tolist()


def fee_stress(run: Experiment, dates: pd.DatetimeIndex, extra_fee_bps: float) -> dict:
    settings = replace(run.settings, fee_bps=run.settings.fee_bps + extra_fee_bps)
    result = run_backtest(run.bars, run.code, run.params, settings)
    stressed = replace(run, settings=settings, result=result)
    _, metrics = window_result(stressed, dates)
    return metrics


def compare(candidate: Experiment, baseline: Experiment,
            settings: ComparisonSettings = ComparisonSettings()) -> Comparison:
    if settings.window not in {"holdout", "full"}:
        raise ValueError("Choose the holdout or full evaluation window.")
    if min(settings.block_size, settings.resamples, settings.top_sessions) < 1 or settings.seed < 0:
        raise ValueError("Use positive block length, resamples and top sessions, and a nonnegative seed.")
    if not isfinite(settings.extra_fee_bps) or settings.extra_fee_bps < 0:
        raise ValueError("Additional fees must be finite and nonnegative.")

    bars = matched_bars(candidate, baseline, settings.window)
    dates = pd.DatetimeIndex(bars["date"], name="date")
    runs = {"candidate": candidate, "baseline": baseline}
    descriptions = {role: describe_run(run) for role, run in runs.items()}
    windows = {role: window_result(run, dates) for role, run in runs.items()}
    daily = pd.concat([window[0].add_prefix(f"{role}_") for role, window in windows.items()], axis=1)
    set_column(daily, "return_difference", daily["candidate_return"] - daily["baseline_return"])
    set_column(daily, "cumulative_return_difference", daily["candidate_cumulative_return"] - daily["baseline_cumulative_return"])
    gaps = daily["return_difference"]
    strongest = gaps.nlargest(settings.top_sessions)
    block_size, interval = bootstrap_mean(gaps.to_numpy(), settings)
    selection = candidate.selection or {}
    trials = selection.get("trials")
    evidence = {
        "candidate": candidate.name, "baseline": baseline.name, "window": settings.window,
        "parameters": candidate.params, "frozen_selection_sha256": selection.get("sha256"),
        "selection_objective": selection.get("objective"), "selection_windows": selection.get("windows"),
        "selected_trial": selection.get("selected_trial"),
        "recorded_trials": len(trials) if trials is not None else None,
        "failed_trials": sum("error" in trial for trial in trials) if trials is not None else None,
        "matched_sessions": len(dates), "candidate_net_pnl": windows["candidate"][1]["net_pnl"],
        "baseline_net_pnl": windows["baseline"][1]["net_pnl"],
        "mean_daily_excess_return_interval": interval,
        "largest_sessions_removed": len(strongest),
        "sum_daily_excess_returns_excluding_largest": float(gaps.drop(strongest.index).sum()),
    }
    summary = {
        "comparison_version": 1,
        "evidence": evidence,
        "runtime": runtime_versions(),
        "inputs": descriptions,
        "settings": asdict(settings),
        "window": {
            "first_session": dates[0].date().isoformat(),
            "last_session": dates[-1].date().isoformat(),
            "sessions": len(dates),
            "matched_bars_sha256": bars_fingerprint(bars),
        },
        "warnings": run_warnings(descriptions["candidate"], descriptions["baseline"]),
        "paired": {
            "mean_daily_return_difference": float(gaps.mean()),
            "cumulative_return_difference": float(daily["cumulative_return_difference"].iloc[-1]),
            "mean_daily_difference_95pct_interval": interval,
            "bootstrap_method": "Circular moving block percentile interval",
            "effective_block_size": block_size,
            "daily_difference_sum": float(gaps.sum()),
            "daily_difference_sum_excluding_top_sessions": float(gaps.drop(strongest.index).sum()),
            "top_sessions": [
                {"date": day.date().isoformat(), "return_difference": float(value)}
                for day, value in strongest.items()
            ],
        },
        "execution": {role: values[1] for role, values in windows.items()},
    }
    if settings.extra_fee_bps:
        stressed = {role: fee_stress(run, dates, settings.extra_fee_bps) for role, run in runs.items()}
        summary["fee_stress"] = {
            "engine_version": ENGINE_VERSION,
            "execution": stressed,
            "cumulative_return_difference": stressed["candidate"]["net_return"] - stressed["baseline"]["net_return"],
        }
    return Comparison(summary, daily.reset_index())


def export_comparison(report: Comparison) -> bytes:
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as bundle:
        bundle.writestr("comparison.json", json.dumps(report.summary, indent=2, allow_nan=False))
        bundle.writestr("daily.csv", report.daily.to_csv(index=False))
    return output.getvalue()
