"""Run a locally authored Python strategy against one historical prefix at a time."""

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from types import MappingProxyType

import numpy as np
import pandas as pd

STARTER_PARAMETERS = {"fast": 20, "slow": 60, "allocation": 1.0}
STARTER_CODE = '''def on_bar(history, params):
    fast = params["fast"]
    slow = params["slow"]
    if not 1 <= fast < slow:
        raise ValueError("Choose 1 <= fast < slow")
    if len(history.close) < slow:
        return 0.0, {}

    fast_sma = history.close[-fast:].mean()
    slow_sma = history.close[-slow:].mean()
    target = params["allocation"] if fast_sma > slow_sma else 0.0
    return target, {"Fast SMA": fast_sma, "Slow SMA": slow_sma}
'''


@dataclass(frozen=True)
class History:
    date: np.ndarray
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray


def compile_strategy(source: str, *, entrypoint: str = "on_bar") -> Callable:
    # The local workstation user owns this code. Python has no in-process sandbox.
    namespace = {"np": np, "pd": pd, "__name__": "user_strategy"}
    exec(compile(source, "<strategy>", "exec"), namespace)
    callback = namespace.get(entrypoint)
    if not callable(callback):
        if entrypoint == "on_bar":
            raise ValueError("Define on_bar(history, params) in the Python editor.")
        raise ValueError(f"Define {entrypoint}(history, params) in the Python strategy.")
    return callback


def history_prefix(arrays: list[np.ndarray], size: int) -> History:
    prefix = [array[:size].copy() for array in arrays]
    for column in prefix:
        column.flags.writeable = False
    return History(*prefix)


def evaluate_signals(
    bars: pd.DataFrame, callback: Callable, parameters: dict
) -> pd.DataFrame:
    arrays = [bars[name].to_numpy(copy=False) for name in History.__annotations__]
    params = MappingProxyType(deepcopy(parameters))
    records = []
    for index, date in enumerate(bars["date"]):
        try:
            history = history_prefix(arrays, index + 1)
            target, indicators = callback(history, params)
            target = float(target)
            if not np.isfinite(target) or not 0 <= target <= 1:
                raise ValueError("Target allocation must be a finite fraction from 0 to 1.")
            if not isinstance(indicators, Mapping):
                raise ValueError("Return a mapping of chart series names to numbers.")
            values = {}
            for name, value in indicators.items():
                if not isinstance(name, str) or not name.strip() or name in {"date", "target"}:
                    raise ValueError("Chart series require unique names other than date and target.")
                number = np.nan if value is None else float(value)
                if np.isinf(number):
                    raise ValueError(f"Chart series {name!r} returned infinity.")
                values[name] = number
            records.append({"date": date, "target": target, **values})
        except Exception as error:
            raise ValueError(f"Strategy on {date:%Y-%m-%d}: {error}") from error
    return pd.DataFrame.from_records(records)
