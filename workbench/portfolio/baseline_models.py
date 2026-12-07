"""Editable daily reference models and the scheduler embedded in each exported replay."""

from dataclasses import asdict, dataclass, field
from datetime import date
from inspect import getsource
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


def select_assets(history, params, *, account):
    """Apply the single-instrument moving-average rule to each eligible instrument."""
    return [symbol for symbol, bars in history.items() if on_bar(bars, params)[0] > 0]


def size_positions(history, active, params, *, account):
    """Inverse trailing volatility. Unallocated weight after the cap stays in cash."""
    inverse = {}
    for symbol in active:
        prices = history[symbol].close[-params["vol_lookback"] - 1:]
        vol = np.std(np.diff(np.log(prices)), ddof=1)
        inverse[symbol] = 1. / max(vol, params["vol_floor"])
    total = sum(inverse.values())
    return {symbol: min(params["weight_cap"], score / total) for symbol, score in inverse.items()}


DEFAULT_COMPONENTS = STARTER_CODE + "\n\n" + getsource(select_assets) + "\n\n" + getsource(size_positions)


def make_policy(mode):
    weights = {}
    sessions = 0

    def on_session(history, params, *, account):
        nonlocal weights, sessions
        today = max(h.date[-1] for h in history.values())
        if params["start"] and str(today)[:10] < params["start"]:
            return {}
        eligible = {s: h for s, h in history.items() if len(h.close) >= params["min_bars"]}
        if not eligible or mode == "cash":
            return {}
        due = sessions % params["rebalance_sessions"] == 0
        sessions += 1
        if not due or (mode == "buy_hold" and sessions > 1):
            return weights

        if mode in ("signal_equal", "full"):
            selected = select_assets(eligible, params, account=account)
            if isinstance(selected, (str, dict)) or selected is None:
                raise ValueError("select_assets must return an iterable of eligible symbol names.")
            active = sorted(set(selected))
            if set(active) - eligible.keys():
                raise ValueError("select_assets returned an ineligible instrument.")
        else:
            active = sorted(eligible)
        if mode in ("passive_sizing", "full"):
            weights = size_positions(eligible, tuple(active), params, account=account) if active else {}
            if not isinstance(weights, dict) or set(weights) - set(active):
                raise ValueError("size_positions must return a weight dictionary for active instruments only.")
        else:
            weights = {s: 1. / len(active) for s in active}
        return weights if mode == "buy_hold" else Rebalance(weights)

    return on_session


ARMS = {
    "passive_equal": "Passive · scheduled equal weight", "signal_equal": "Signal · equal weight",
    "passive_sizing": "Passive · selected sizing", "full": "Signal · selected sizing",
    "cash": "Cash (0%)", "buy_hold": "Buy and hold · initial equal weight",
}


def policy_source(mode, components):
    if mode not in ARMS:
        raise ValueError("Unknown baseline model.")
    return ("from workbench.portfolio.engine import Rebalance\n\n" + components.strip() + "\n\n"
            + getsource(make_policy) + f"\non_session = make_policy({mode!r})\n")
