"""Chronological parameter selection with one continuous out-of-sample account."""

from dataclasses import asdict, dataclass, replace
from io import BytesIO
import json
from zipfile import ZIP_DEFLATED, ZipFile

import pandas as pd

from workbench.engine import ENGINE_VERSION, performance, run_backtest
from workbench.ledger import LEDGER_TABLE_NAMES
from workbench.research.study import OBJECTIVE, bars_fingerprint, metric_values, score_grid
from workbench.storage import runtime_versions
from workbench.strategy import compile_strategy, evaluate_signals


@dataclass(frozen=True)
class WalkForwardPlan:
    train_sessions: int
    validation_sessions: int
    test_sessions: int
    mode: str = "rolling"
    gap_sessions: int = 0

    def __post_init__(self):
        for field in ("train_sessions", "validation_sessions", "test_sessions"):
            value = getattr(self, field)
            if type(value) is not int or value < 1:
                raise ValueError(f"{field} must be a positive whole number.")
        if type(self.gap_sessions) is not int or self.gap_sessions < 0:
            raise ValueError("gap_sessions must be a nonnegative whole number.")
        if self.mode not in ("rolling", "expanding"):
            raise ValueError("Training mode must be rolling or expanding.")


@dataclass
class WalkForwardReport:
    manifest: dict
    bars: pd.DataFrame
    folds: pd.DataFrame
    equity: pd.DataFrame
    signals: pd.DataFrame
    ledger: object


def run_walk_forward(name, bars, code, params, grid, settings, plan):
    if not isinstance(params, dict) or not isinstance(grid, dict):
        raise ValueError("Parameters and grid must be JSON objects.")
    json.dumps([params, grid], allow_nan=False)
    dates = bars["date"]
    if bars["symbol"].nunique() != 1 or not dates.is_monotonic_increasing or not dates.is_unique:
        raise ValueError("Walk-forward testing needs one symbol with unique sessions in date order.")

    first_test = plan.train_sessions + plan.validation_sessions + plan.gap_sessions
    if first_test >= len(bars):
        raise ValueError(f"Select at least {first_test + 1} bars to leave a test session after development.")
    records, selections, signals = [], [], []
    for fold, test_start in enumerate(range(first_test, len(bars), plan.test_sessions), start=1):
        test_stop = min(test_start + plan.test_sessions, len(bars))
        validation_stop = test_start - plan.gap_sessions
        validation_start = validation_stop - plan.validation_sessions
        train_start = validation_start - plan.train_sessions if plan.mode == "rolling" else 0
        development = bars.iloc[train_start:validation_stop]
        try:
            trials, winner = score_grid(development, validation_start - train_start, code, params, grid, settings)
        except ValueError as error:
            raise ValueError(f"Fold {fold}: {error}") from error
        chosen = trials[winner]["parameters"]

        # The incoming policy owns the close before its first test open. Replay its
        # history so callbacks with private state have the same warm-up as in selection.
        decision_start = test_start - 1
        decision_stop = test_stop - 1
        history = bars.iloc[train_start:decision_stop]
        targets = evaluate_signals(history, compile_strategy(code), chosen)
        decisions = targets.iloc[decision_start - train_start:][["date", "target"]]
        signals.append(decisions.assign(decision_fold=fold))
        records.append({
            "fold": fold, "train_start": dates.iloc[train_start].date().isoformat(),
            "train_end": dates.iloc[validation_start - 1].date().isoformat(),
            "validation_start": dates.iloc[validation_start].date().isoformat(),
            "validation_end": dates.iloc[validation_stop - 1].date().isoformat(),
            "test_start": dates.iloc[test_start].date().isoformat(),
            "test_end": dates.iloc[test_stop - 1].date().isoformat(),
            "test_sessions": test_stop - test_start, "selected_trial": winner + 1,
            "parameters": json.dumps(chosen, sort_keys=True, allow_nan=False),
            "validation_return": trials[winner]["validation"][OBJECTIVE],
        })
        selections.append({"fold": fold, "selected_trial": winner + 1, "trials": trials})

    live_bars = bars.iloc[first_test - 1:].reset_index(drop=True)
    live_signals = pd.concat(signals, ignore_index=True)
    execution = replace(settings, holdout_bars=len(live_bars) - 1)
    # Each decision belongs to the following observed session. At the terminal
    # close the ledger still needs a mark, but there is no new policy decision.
    last_mark = live_signals.iloc[[-1]].assign(date=dates.iloc[-1])
    ledger_signals = pd.concat([live_signals, last_mark], ignore_index=True)
    live = run_backtest(live_bars, code, params, execution, signal_table=ledger_signals)
    for record in records:
        offset = 1 + (record["fold"] - 1) * plan.test_sessions
        metrics = metric_values(performance(live, execution, start=offset, stop=offset + record["test_sessions"]))
        record.update(test_return=metrics["Net return"], max_drawdown=metrics["Max drawdown"],
                      fills=metrics["Fills"], trading_costs=metrics["Trading costs"])
    equity = live.equity.iloc[1:].assign(
        test_fold=[r["fold"] for r in records for _ in range(r["test_sessions"])],
        benchmark=live.equity["benchmark"].iloc[1:] / live.equity["benchmark"].iloc[0] * execution.capital,
    )
    manifest = {
        "version": 1, "name": name, "symbol": str(bars["symbol"].iloc[0]),
        "engine_version": ENGINE_VERSION, "runtime": runtime_versions(),
        "data_start": dates.iloc[0].date().isoformat(), "data_end": dates.iloc[-1].date().isoformat(),
        "bars_sha256": bars_fingerprint(bars), "strategy": code, "parameters": params, "grid": grid,
        "plan": asdict(plan), "execution_settings": asdict(execution), "objective": OBJECTIVE,
        "first_test": records[0]["test_start"], "last_test": records[-1]["test_end"],
        "test_sessions": len(equity), "fold_count": len(records),
        "summary": metric_values(performance(live, execution, start=1)), "selections": selections,
    }
    return WalkForwardReport(manifest, bars, pd.DataFrame(records), equity, live_signals, live.ledger)


def export_walk_forward(report):
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("walk-forward.json", json.dumps(report.manifest, indent=2, allow_nan=False))
        tables = {"bars": report.bars, "folds": report.folds, "equity": report.equity, "signals": report.signals}
        tables.update({name: getattr(report.ledger, name) for name in LEDGER_TABLE_NAMES})
        for name, table in tables.items():
            archive.writestr(f"{name}.csv", table.to_csv(index=False))
    return output.getvalue()
