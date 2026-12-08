"""Editable daily reference models and the scheduler embedded in each exported replay."""

from dataclasses import asdict, dataclass, field
from datetime import date
from importlib.resources import files
import json
from math import isfinite

import numpy as np
from workbench.portfolio.engine import Rebalance
from workbench.strategy import STARTER_CODE, compile_strategy

on_bar = compile_strategy(STARTER_CODE)


@dataclass(frozen=True)
class BaselinePlan:
    fast: int = 20
    slow: int = 60
    vol_lookback: int = 20
    weight_cap: float = 1.
    vol_floor: float = 0.001
    rebalance_sessions: int = 5
    ewma_decay: float = 0.94
    variance_horizon: int = 5
    start: str | None = None
    parameters: dict = field(default_factory=dict)

    def __post_init__(self):
        for name in ("fast", "slow", "vol_lookback", "rebalance_sessions", "variance_horizon"):
            value = getattr(self, name)
            if type(value) is not int or value < 1:
                raise ValueError(f"{name} must be a positive integer.")
        if self.fast >= self.slow or self.vol_lookback < 2:
            raise ValueError("Use fast < slow and a volatility lookback of at least two returns.")
        if not 0 < self.weight_cap <= 1 or not isfinite(self.vol_floor) or self.vol_floor <= 0:
            raise ValueError("Use a positive volatility floor and a per-asset weight cap in (0, 1].")
        if not 0 < self.ewma_decay < 1:
            raise ValueError("EWMA decay must be strictly between zero and one.")
        if self.start is not None and date.fromisoformat(self.start).isoformat() != self.start:
            raise ValueError("Use YYYY-MM-DD for the first allowed decision.")
        if not isinstance(self.parameters, dict):
            raise ValueError("Custom parameters must be a JSON object.")
        json.dumps(self.parameters, allow_nan=False)

    def strategy_parameters(self):
        return {**asdict(self), "allocation": 1., "min_bars": max(self.slow, self.vol_lookback + 1)}


_templates = files("workbench.portfolio").joinpath("templates")
_component_source = _templates.joinpath("components.py.txt").read_text(encoding="utf-8")
_scheduler_source = _templates.joinpath("scheduler.py.txt").read_text(encoding="utf-8")
DEFAULT_COMPONENTS = STARTER_CODE + "\n\n" + _component_source
# Also expose the editable functions to callers importing this module directly.
exec(compile(_component_source + "\n" + _scheduler_source, "<baseline templates>", "exec"), globals())


ARMS = {
    "passive_equal": "Passive · scheduled equal weight", "signal_equal": "Signal · equal weight",
    "passive_sizing": "Passive · selected sizing", "full": "Signal · selected sizing",
    "cash": "Cash (0%)", "buy_hold": "Buy and hold · initial equal weight",
}


def policy_source(mode, components):
    if mode not in ARMS:
        raise ValueError("Unknown baseline model.")
    return ("from workbench.portfolio.engine import Rebalance\n\n" + components.strip() + "\n\n"
            + _scheduler_source + f"\non_session = make_policy({mode!r})\n")
