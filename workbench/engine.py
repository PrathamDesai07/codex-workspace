"""Next-open execution and mark-to-market accounting for a single daily series."""

from dataclasses import dataclass

import numpy as np
import pandas as pd

from workbench.strategy import compile_strategy, evaluate_signals

ENGINE_VERSION = "1"
ORDER_COLUMNS = [
    "id", "signal_date", "fill_date", "status", "side", "target", "quantity",
    "reference_price", "fill_price", "fee", "slippage", "realized_pnl", "reason",
]


@dataclass(frozen=True)
class Settings:
    capital: float
    fee_bps: float
    slippage_bps: float
    holdout_bars: int


@dataclass(frozen=True)
class Result:
    equity: pd.DataFrame
    orders: pd.DataFrame
    signals: pd.DataFrame


def run_backtest(bars: pd.DataFrame, code: str, params: dict, settings: Settings) -> Result:
    if len(bars) < 2 or not 1 <= settings.holdout_bars < len(bars):
        raise ValueError("The development and holdout windows each need at least one bar.")
    if bars["symbol"].nunique() != 1 or not bars["date"].is_monotonic_increasing:
        raise ValueError("Backtests need one symbol with bars in date order.")
    if not np.isfinite(settings.capital) or settings.capital <= 0:
        raise ValueError("Starting capital must be positive.")
    fee, slippage = settings.fee_bps / 10_000, settings.slippage_bps / 10_000
    if not (0 <= fee <= 0.1 and 0 <= slippage <= 0.1):
        raise ValueError("Fee and slippage must each be between 0 and 1,000 bps.")

    signals = evaluate_signals(bars, compile_strategy(code), params)
    targets = signals["target"].to_numpy()
    cash, shares, avg_cost, last_target = settings.capital, 0.0, 0.0, 0.0
    benchmark_shares = settings.capital / float(bars["open"].iloc[0])
    equity, orders = [], []
    for i, bar in enumerate(bars.itertuples(index=False)):
        if i and targets[i - 1] != last_target:
            target = targets[i - 1]
            open_equity = cash + shares * bar.open
            gap = target * open_equity - shares * bar.open
            if abs(gap) > 1e-10:
                direction = 1 if gap > 0 else -1
                fill_price = bar.open * (1 + direction * slippage)
                unit_cost = abs(fill_price - bar.open) + fill_price * fee
                change = gap / (bar.open + direction * target * unit_cost)
                change = min(change, cash / (fill_price * (1 + fee))) if direction > 0 else max(change, -shares)
                quantity = abs(change)
                commission = quantity * fill_price * fee
                realized = None
                if direction > 0:
                    avg_cost = (avg_cost * shares + quantity * fill_price + commission) / (shares + quantity)
                else:
                    realized = quantity * (fill_price - avg_cost) - commission
                cash = max(0.0, cash - change * fill_price - commission)
                shares = max(0.0, shares + change)
                if shares == 0:
                    avg_cost = 0.0
                orders.append({
                    "id": len(orders) + 1,
                    "signal_date": bars["date"].iloc[i - 1],
                    "fill_date": bar.date,
                    "status": "Filled",
                    "side": "Buy" if direction > 0 else "Sell",
                    "target": target,
                    "quantity": quantity,
                    "reference_price": bar.open,
                    "fill_price": fill_price,
                    "fee": commission,
                    "slippage": quantity * abs(fill_price - bar.open),
                    "realized_pnl": realized,
                    "reason": "",
                })
            last_target = target

        position = shares * bar.close
        nav = cash + position
        equity.append({
            "date": bar.date,
            "equity": nav,
            "benchmark": benchmark_shares * bar.close,
            "cash": cash,
            "shares": shares,
            "exposure": position / nav,
        })

    if targets[-1] != last_target:
        orders.append({
            "id": len(orders) + 1,
            "signal_date": bars["date"].iloc[-1],
            "status": "Unfilled",
            "target": targets[-1],
            "reason": "No next bar to execute the signal",
        })
    orders = pd.DataFrame.from_records(orders, columns=ORDER_COLUMNS)
    curve = pd.DataFrame.from_records(equity)
    curve["drawdown"] = drawdown(curve["equity"], settings.capital)
    curve["return"] = daily_returns(curve["equity"], settings.capital)
    return Result(curve, orders, signals)


def daily_returns(equity: pd.Series, starting_value: float) -> pd.Series:
    return equity / equity.shift(1, fill_value=starting_value) - 1


def drawdown(equity: pd.Series, starting_value: float) -> pd.Series:
    return equity / equity.cummax().clip(lower=starting_value) - 1


def performance(result: Result, settings: Settings, start: int = 0, stop: int | None = None) -> dict:
    equity = result.equity
    window = equity.iloc[start:stop]
    baseline = settings.capital if start == 0 else equity["equity"].iloc[start - 1]
    benchmark_baseline = settings.capital if start == 0 else equity["benchmark"].iloc[start - 1]
    returns = daily_returns(window["equity"], baseline)
    standard_deviation = returns.std(ddof=1)
    net = window["equity"].iloc[-1] / baseline - 1
    fill_dates = pd.to_datetime(result.orders["fill_date"])
    orders = result.orders.loc[fill_dates.between(window["date"].iloc[0], window["date"].iloc[-1])]
    turnover = (orders["quantity"] * orders["fill_price"]).sum() / window["equity"].mean()
    return {
        "Net return": net,
        "Benchmark return": window["benchmark"].iloc[-1] / benchmark_baseline - 1,
        "Annualized return": (1 + net) ** (252 / len(window)) - 1 if len(window) >= 2 else np.nan,
        "Annualized volatility": standard_deviation * np.sqrt(252),
        "Sharpe ratio": returns.mean() / standard_deviation * np.sqrt(252) if standard_deviation > 0 else np.nan,
        "Max drawdown": drawdown(window["equity"], baseline).min(),
        "Turnover": turnover,
        "Trading costs": orders["fee"].sum() + orders["slippage"].sum(),
        "Net realized P&L": orders["realized_pnl"].sum(),
        "Fills": len(orders),
    }
