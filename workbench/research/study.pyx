"""Select parameters on validation bars and evaluate the frozen selection on test bars."""

from dataclasses import asdict, replace
from hashlib import sha256
from itertools import product
import json
from math import isfinite

import pandas as pd

from workbench.data import Dataset
from workbench.engine import ENGINE_VERSION, Settings, performance, run_backtest
from workbench.experiment import execute
from workbench.storage import Experiment, runtime_versions

SELECTION_VERSION = 1
OBJECTIVE = "Net return"


def metric_values(metrics: dict) -> dict:
    return {
        name: int(value) if name == "Fills" else float(value) if isfinite(value) else None
        for name, value in metrics.items()
    }


def bars_fingerprint(bars: pd.DataFrame) -> str:
    return sha256(bars.to_csv(index=False).encode("utf-8")).hexdigest()


def selection_fingerprint(selection: dict) -> str:
    record = {name: value for name, value in selection.items() if name != "sha256"}
    contents = json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(contents.encode("utf-8")).hexdigest()


def score_grid(development_bars, train_stop, code, params, grid, settings, *, record_trial=None):
    """Rank candidates using only the validation suffix of the supplied history."""
    if not grid or any(not isinstance(values, list) or not values for values in grid.values()):
        raise ValueError("Give each parameter in the grid a nonempty array of candidate values.")

    validation_settings = replace(settings, holdout_bars=len(development_bars) - train_stop)
    trials = []
    for values in product(*grid.values()):
        candidate = {**params, **dict(zip(grid, values))}
        try:
            result = run_backtest(development_bars, code, candidate, validation_settings)
        except ValueError as error:
            trials.append({"parameters": candidate, "error": str(error)})
        else:
            metrics = metric_values(performance(result, validation_settings, start=train_stop))
            if metrics[OBJECTIVE] is None:
                trials.append({"parameters": candidate, "error": "Validation net return is not finite."})
            else:
                trials.append({"parameters": candidate, "validation": metrics})
        if record_trial is not None:
            record_trial(len(trials), trials[-1])

    completed = [i for i, trial in enumerate(trials) if "validation" in trial]
    if not completed:
        raise ValueError(f"No grid candidate completed. First error: {trials[0]['error']}")
    winner = max(completed, key=lambda i: trials[i]["validation"][OBJECTIVE])
    return trials, winner


def select_parameters(name: str, bars: pd.DataFrame, code: str, params: dict, grid: dict,
                      settings: Settings, train_end: str, validation_end: str, *, record_trial=None) -> dict:
    dates = bars["date"]
    train_stop = int(dates.searchsorted(pd.Timestamp(train_end), side="right"))
    validation_stop = int(dates.searchsorted(pd.Timestamp(validation_end), side="right"))
    if not 0 < train_stop < validation_stop < len(bars):
        raise ValueError("The boundaries must leave at least one bar in each of train, validation, and test.")
    trials, winner = score_grid(bars.iloc[:validation_stop], train_stop, code, params, grid, settings,
                                record_trial=record_trial)
    selection = {
        "version": SELECTION_VERSION,
        "name": name,
        "engine_version": ENGINE_VERSION,
        "runtime": runtime_versions(),
        "strategy": code,
        "dataset": {
            "symbol": str(bars["symbol"].iloc[0]),
            "start": dates.iloc[0].date().isoformat(),
            "end": dates.iloc[-1].date().isoformat(),
            "bars_sha256": bars_fingerprint(bars),
        },
        "windows": {
            "train_end": dates.iloc[train_stop - 1].date().isoformat(),
            "validation_start": dates.iloc[train_stop].date().isoformat(),
            "validation_end": dates.iloc[validation_stop - 1].date().isoformat(),
            "test_start": dates.iloc[validation_stop].date().isoformat(),
        },
        "settings": asdict(replace(settings, holdout_bars=len(bars) - validation_stop)),
        "objective": OBJECTIVE,
        "selected_trial": winner + 1,
        "trials": trials,
    }
    selection["sha256"] = selection_fingerprint(selection)
    return selection


def evaluate_selection(selection: dict, dataset: Dataset, bars: pd.DataFrame, *, on_test_start=None) -> Experiment:
    if selection.get("version") != SELECTION_VERSION:
        raise ValueError("Unsupported selection file version.")
    if selection.get("sha256") != selection_fingerprint(selection):
        raise ValueError("The selection file differs from the frozen configuration.")
    if selection["engine_version"] not in {"1", "2", ENGINE_VERSION}:
        raise ValueError("The selection was made with a different engine version.")
    if bars_fingerprint(bars) != selection["dataset"]["bars_sha256"]:
        raise ValueError("The selected bars differ from the data recorded in the selection file.")

    settings = Settings(**selection["settings"])
    if not 1 <= settings.holdout_bars < len(bars):
        raise ValueError("The selection must contain a nonempty test window after development.")
    test_start = bars["date"].iloc[len(bars) - settings.holdout_bars].date().isoformat()
    if test_start != selection["windows"]["test_start"]:
        raise ValueError("The test settings and the recorded test start differ.")
    trials = selection["trials"]
    selected = selection["selected_trial"]
    if type(selected) is not int or not 1 <= selected <= len(trials):
        raise ValueError("The selected trial is outside the recorded grid.")
    trial = trials[selected - 1]
    if "validation" not in trial:
        raise ValueError("The selected trial did not complete validation.")

    metadata = {
        field: selection[field]
        for field in ("dataset", "windows", "runtime", "objective", "selected_trial", "trials", "sha256")
    }
    if on_test_start is not None:
        on_test_start(selection["sha256"])
    return execute(selection["name"], dataset, bars, selection["strategy"], trial["parameters"],
                   settings, selection=metadata)
