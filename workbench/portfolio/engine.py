"""Daily multi-instrument simulation in a single account currency."""

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from inspect import Parameter, signature
from math import fsum, isfinite
import re
from types import MappingProxyType

import pandas as pd

from workbench.engine import daily_returns, drawdown
from workbench.strategy import History, compile_strategy, history_prefix


PORTFOLIO_ENGINE_VERSION = "3"
EQUAL_WEIGHT = """def on_session(history, params):
    weight = 1 / len(history)
    return {symbol: weight for symbol in history}
"""
ORDER_FIELDS = (
    "id", "symbol", "signal_date", "execution_date", "target", "side", "requested_quantity",
    "filled_quantity", "known_volume", "status", "reason",
)
FILL_FIELDS = (
    "order_id", "symbol", "execution_date", "side", "quantity", "reference_price",
    "price", "fee", "slippage", "cash_change", "cash_after",
)
POSITION_FIELDS = ("date", "symbol", "quantity", "price", "marked_on", "market_value")


@dataclass(frozen=True)
class PortfolioSettings:
    capital: float
    currency: str
    fee_bps: float = 0.0
    slippage_bps: float = 0.0
    max_volume_share: float | None = None
    execution_delay_sessions: int = 1

    def __post_init__(self) -> None:
        if type(self.execution_delay_sessions) is not int or self.execution_delay_sessions < 1:
            raise ValueError("Execution delay must be a positive integer number of instrument sessions.")
        if not isfinite(self.capital) or self.capital <= 0:
            raise ValueError("Starting capital must be positive and finite.")
        if not isinstance(self.currency, str) or re.fullmatch("[A-Z]{3}", self.currency) is None:
            raise ValueError("Use a three-letter uppercase account currency, such as USD.")
        if not all(0 <= value <= 1_000 for value in (self.fee_bps, self.slippage_bps)):
            raise ValueError("Fee and slippage must each be between 0 and 1,000 bps.")
        if self.max_volume_share is not None and not 0 <= self.max_volume_share <= 1:
            raise ValueError("Maximum volume share must be between 0 and 1.")


@dataclass(frozen=True)
class PortfolioResult:
    equity: pd.DataFrame
    orders: pd.DataFrame
    fills: pd.DataFrame
    positions: pd.DataFrame
    forecasts: pd.DataFrame | None = None

    def tables(self) -> dict[str, pd.DataFrame]:
        tables = {name: getattr(self, name) for name in ("equity", "orders", "fills", "positions")}
        if self.forecasts is not None:
            tables["forecasts"] = self.forecasts
        return tables


@dataclass(frozen=True)
class Rebalance:
    """Reissue valid target weights even when their numeric values are unchanged."""
    weights: Mapping[str, float]


@dataclass(frozen=True)
class AccountSnapshot:
    cash: float
    equity: float
    quantities: Mapping[str, float]


@dataclass(frozen=True)
class DecisionEdit:
    """Change one submitted target instruction. Later strategy calls run normally."""
    date: pd.Timestamp
    symbol: str
    action: str
    target: float | None = None
    extra_sessions: int = 1

    def __post_init__(self):
        if self.action not in {"skip", "resize", "delay"}:
            raise ValueError("Choose skip, resize or delay.")
        if self.target is not None and self.action != "resize":
            raise ValueError("A replacement target applies only to a resize.")
        if self.extra_sessions != 1 and self.action != "delay":
            raise ValueError("Additional sessions apply only to a delay.")
        if self.action == "resize" and (self.target is None or not 0 <= self.target <= 1):
            raise ValueError("Supply a replacement target weight between 0 and 1.")
        if self.action == "delay" and (type(self.extra_sessions) is not int or self.extra_sessions < 1):
            raise ValueError("Additional delay must be a positive whole number of instrument sessions.")


@dataclass
class OpenOrder:
    record: dict
    reference: float
    price: float
    requested: float
    executable: float
    buy: bool

    def buy_cost(self, fee_rate: float) -> float:
        return self.executable * self.price * (1 + fee_rate)


class PortfolioAccount:
    def __init__(self, settings: PortfolioSettings) -> None:
        self.settings = settings
        self.cash = settings.capital
        self.quantity: dict[str, float] = {}
        self.orders: list[dict] = []
        self.fills: list[dict] = []
        self.pending: dict[str, dict] = {}

    def queue_target(self, symbol: str, date: pd.Timestamp, target: float, volume: float,
                     extra_sessions: int = 0) -> None:
        if symbol in self.pending:
            self.pending[symbol].update(status="Superseded", reason="Target changed before the next available open")
        order = {
            "_opens": -extra_sessions,
            "id": len(self.orders) + 1, "symbol": symbol, "signal_date": date, "target": target,
            "known_volume": volume, "status": "Unfilled", "reason": "No later bar for this instrument",
        }
        self.pending[symbol] = order
        self.orders.append(order)

    def fill_open(self, date: pd.Timestamp, opening: dict[str, float], last_close: dict[str, float]) -> None:
        marked_at_open = last_close | opening
        equity = self.cash + fsum(shares * marked_at_open[symbol] for symbol, shares in self.quantity.items())
        sells, buys = [], []
        slippage = self.settings.slippage_bps / 10_000
        fee_rate = self.settings.fee_bps / 10_000
        for symbol in sorted(self.pending.keys() & opening.keys()):
            order = self.pending[symbol]
            order["_opens"] = order.get("_opens", 0) + 1
            if order["_opens"] < self.settings.execution_delay_sessions:
                continue
            del self.pending[symbol]
            reference = opening[symbol]
            held = self.quantity.get(symbol, 0.0)
            gap = order["target"] * equity - held * reference
            if abs(gap) <= 1e-10:
                order.update(execution_date=date, requested_quantity=0.0, filled_quantity=0.0,
                             status="No trade", reason="Target already met at the open")
                continue
            buy = gap > 0
            direction = 1 if buy else -1
            price = reference * (1 + direction * slippage)
            requested = abs(gap) / reference
            if not buy:
                requested = held if order["target"] == 0 else min(held, requested)
            cap = self.settings.max_volume_share
            executable = requested if cap is None else min(requested, cap * order["known_volume"])
            attempt = OpenOrder(order, reference, price, requested, executable, buy)
            (buys if buy else sells).append(attempt)

        for attempt in sells:
            self._book(date, attempt, attempt.executable, fee_rate)
        buy_cost = fsum(attempt.buy_cost(fee_rate) for attempt in buys)
        scale = min(1.0, self.cash / buy_cost) if buy_cost else 1.0
        for attempt in buys:
            self._book(date, attempt, attempt.executable * scale, fee_rate)

    def _book(self, date: pd.Timestamp, attempt: OpenOrder, quantity: float, fee_rate: float) -> None:
        order = attempt.record
        side, symbol = ("Buy" if attempt.buy else "Sell"), order["symbol"]
        quantity = min(quantity, self.cash / (attempt.price * (1 + fee_rate))) if attempt.buy else quantity
        cash_limited = quantity < attempt.executable and abs(quantity - attempt.executable) > 1e-10
        volume_limited = attempt.executable < attempt.requested
        reasons = [reason for condition, reason in (
            (volume_limited, "Participation cap"), (cash_limited, "Shared cash limit"),
        ) if condition]
        status = "Rejected" if quantity == 0 else "Partially filled" if reasons else "Filled"
        order.update(execution_date=date, side=side, requested_quantity=attempt.requested,
                     filled_quantity=quantity, status=status, reason=", ".join(reasons))
        if not quantity:
            return
        change = quantity if attempt.buy else -quantity
        fee = quantity * attempt.price * fee_rate
        next_cash = max(0.0, self.cash - change * attempt.price - fee)
        held = self.quantity.get(symbol, 0.0) + change
        if held > 0:
            self.quantity[symbol] = held
        else:
            self.quantity.pop(symbol, None)
        self.fills.append({
            "order_id": order["id"], "symbol": symbol, "execution_date": date, "side": side,
            "quantity": quantity, "reference_price": attempt.reference, "price": attempt.price,
            "fee": fee, "slippage": quantity * abs(attempt.price - attempt.reference),
            "cash_change": next_cash - self.cash, "cash_after": next_cash,
        })
        self.cash = next_cash


def _session_instruction(callback, histories: dict[str, History], params: Mapping, date: pd.Timestamp,
                         account: AccountSnapshot | None) -> tuple[dict, dict, bool]:
    try:
        kwargs = {"account": account} if account is not None else {}
        decision = callback(MappingProxyType(histories), params, **kwargs)
        weights, forecasts = decision if isinstance(decision, tuple) else (decision, {})
        rebalance = isinstance(weights, Rebalance)
        if rebalance:
            weights = weights.weights
        if not isinstance(forecasts, Mapping) or set(forecasts) - histories.keys():
            raise ValueError("Forecasts must map observed symbols to numeric scores.")
        forecasts = {symbol: float(value) for symbol, value in forecasts.items()}
        if not all(isfinite(value) for value in forecasts.values()):
            raise ValueError("Forecast scores must be finite.")
        if not isinstance(weights, Mapping) or set(weights) - histories.keys():
            raise ValueError("Return a mapping of observed instrument symbols to target weights.")
        weights = {symbol: float(value) for symbol, value in weights.items()}
        if not all(isfinite(weight) and 0 <= weight <= 1 for weight in weights.values()):
            raise ValueError("Each target weight must be between 0 and 1.")
        if fsum(weights.values()) > 1.0 + 1e-12:
            raise ValueError("Target weights must sum to at most 1.")
        return weights, forecasts, rebalance
    except Exception as error:
        raise ValueError(f"Strategy on {date:%Y-%m-%d}: {error}") from error


def session_decision(callback, histories, params, date, account):
    weights, forecasts, _ = _session_instruction(callback, histories, params, date, account)
    return weights, forecasts


def run_portfolio(bars: pd.DataFrame, code: str, params: dict, settings: PortfolioSettings,
                  *, edit: DecisionEdit | None = None) -> PortfolioResult:
    if bars["date"].nunique() < 2 or not bars["date"].is_monotonic_increasing:
        raise ValueError("Portfolio backtests require at least two sessions sorted by date.")
    if bars.duplicated(["date", "symbol"]).any():
        raise ValueError("Portfolio backtests require unique date and symbol pairs.")
    callback = compile_strategy(code, entrypoint="on_session")
    account_arg = signature(callback).parameters.get("account")
    uses_account = account_arg is not None and account_arg.kind == Parameter.KEYWORD_ONLY
    parameters = MappingProxyType(deepcopy(params))
    arrays = {symbol: [group[name].to_numpy(copy=False) for name in History.__annotations__]
              for symbol, group in bars.groupby("symbol", sort=True)}
    lengths = dict.fromkeys(arrays, 0)
    last_close, last_volume, last_date, targets = {}, {}, {}, {}
    account = PortfolioAccount(settings)
    equity, positions, forecasts = [], [], []
    edited = False
    for date, session in bars.groupby("date", sort=False):
        account.fill_open(date, dict(zip(session["symbol"], session["open"], strict=True)), last_close)
        for bar in session.itertuples(index=False):
            lengths[bar.symbol] += 1
            last_close[bar.symbol] = bar.close
            last_volume[bar.symbol] = bar.volume
            last_date[bar.symbol] = date

        marked_positions = [{
            "date": date, "symbol": symbol, "quantity": quantity, "price": last_close[symbol],
            "marked_on": last_date[symbol], "market_value": quantity * last_close[symbol],
        } for symbol, quantity in sorted(account.quantity.items())]
        positions.extend(marked_positions)
        market_value = fsum(position["market_value"] for position in marked_positions)
        equity.append({"date": date, "cash": account.cash, "market_value": market_value,
                       "equity": account.cash + market_value})
        histories = {symbol: history_prefix(arrays[symbol], length) for symbol, length in lengths.items() if length}
        snapshot = (AccountSnapshot(account.cash, equity[-1]["equity"], MappingProxyType(account.quantity.copy()))
                    if uses_account else None)
        weights, scores, rebalance = _session_instruction(callback, histories, parameters, date, snapshot)
        forecasts.extend({"date": date, "symbol": symbol, "score": score} for symbol, score in sorted(scores.items()))
        for symbol in histories:
            target = weights.get(symbol, 0.0)
            refresh = rebalance and symbol not in account.pending and (target > 0 or symbol in account.quantity)
            if refresh or target != targets.get(symbol, 0.0):
                extra_sessions = 0
                if edit and (date, symbol) == (edit.date, edit.symbol):
                    edited = True
                    if edit.action == "skip":
                        continue
                    if edit.action == "resize":
                        target = edit.target
                    elif edit.action == "delay":
                        extra_sessions = edit.extra_sessions
                account.queue_target(symbol, date, target, last_volume[symbol], extra_sessions)
        targets = weights

    if edit and not edited:
        raise ValueError("The selected session and symbol have no changed target to edit.")
    curve = pd.DataFrame(equity)
    curve["return"] = daily_returns(curve["equity"], settings.capital)
    curve["drawdown"] = drawdown(curve["equity"], settings.capital)
    return PortfolioResult(curve, pd.DataFrame(account.orders, columns=ORDER_FIELDS),
                           pd.DataFrame(account.fills, columns=FILL_FIELDS),
                           pd.DataFrame(positions, columns=POSITION_FIELDS),
                           pd.DataFrame(forecasts) if forecasts else None)
