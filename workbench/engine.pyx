"""Scheduled open execution and mark-to-market accounting for a single daily series."""

from workbench._frame cimport set_column

from dataclasses import dataclass

import numpy as np
import pandas as pd

from workbench.ledger import ORDER_COLUMNS as ORDER_COLUMNS
from workbench.ledger import DailyLedger, LedgerTables
from workbench.strategy import compile_strategy, evaluate_signals

ENGINE_VERSION = "3"


@dataclass(frozen=True)
class Settings:
    capital: float
    fee_bps: float
    slippage_bps: float
    holdout_bars: int
    max_volume_share: float | None = None
    execution_delay_sessions: int = 1


@dataclass(frozen=True)
class Result:
    equity: pd.DataFrame
    orders: pd.DataFrame
    signals: pd.DataFrame
    ledger: LedgerTables | None = None


def run_backtest(bars: pd.DataFrame, code: str, params: dict, settings: Settings,
                 *, signal_table: pd.DataFrame | None = None) -> Result:
    if len(bars) < 2 or not 1 <= settings.holdout_bars < len(bars):
        raise ValueError("The development and holdout windows each need at least one bar.")
    if bars["symbol"].nunique() != 1 or not bars["date"].is_monotonic_increasing:
        raise ValueError("Backtests need one symbol with bars in date order.")
    if not np.isfinite(settings.capital) or settings.capital <= 0:
        raise ValueError("Starting capital must be positive.")
    fee, slippage = settings.fee_bps / 10_000, settings.slippage_bps / 10_000
    if not (0 <= fee <= 0.1 and 0 <= slippage <= 0.1):
        raise ValueError("Fee and slippage must each be between 0 and 1,000 bps.")
    delay = settings.execution_delay_sessions
    if type(delay) is not int or delay < 1:
        raise ValueError("Execution delay must be a positive whole number of sessions.")
    limit_share = settings.max_volume_share
    volumes = None
    if limit_share is not None:
        if not 0 <= limit_share <= 1:
            raise ValueError("Maximum volume share must be between 0 and 1.")
        volumes = bars["volume"].to_numpy(dtype=float)
        if not np.isfinite(volumes).all() or (volumes < 0).any():
            raise ValueError("A volume limit requires finite, nonnegative daily volume.")

    if signal_table is None:
        signals = evaluate_signals(bars, compile_strategy(code), params)
    else:
        if not signal_table["date"].reset_index(drop=True).equals(bars["date"].reset_index(drop=True)):
            raise ValueError("Reused signals must match the backtest sessions.")
        signals = signal_table
    targets = signals["target"].to_numpy()
    dates = bars["date"]
    ledger = DailyLedger(settings.capital, str(bars["symbol"].iloc[0]), dates.iloc[0], fee, slippage)
    target_changes = np.flatnonzero(targets != np.r_[0.0, targets[:-1]]).tolist()
    scheduled = {index + delay: index for index in target_changes}
    benchmark_shares = settings.capital / float(bars["open"].iloc[0])
    equity = []
    for i, bar in enumerate(bars.itertuples(index=False)):
        if i in scheduled:
            signal_index = scheduled[i]
            limit = None if volumes is None else limit_share * volumes[signal_index]
            ledger.rebalance(dates.iloc[signal_index], bar.date, targets[signal_index], bar.open, limit)

        position = ledger.mark(bar.date, bar.close)
        nav = ledger.cash + position
        equity.append({
            "date": bar.date,
            "equity": nav,
            "benchmark": benchmark_shares * bar.close,
            "cash": ledger.cash,
            "shares": ledger.quantity,
            "exposure": position / nav,
        })

    for signal_index in target_changes:
        if signal_index + delay >= len(bars):
            ledger.record_unfilled(dates.iloc[signal_index], targets[signal_index], delay)
    curve = pd.DataFrame.from_records(equity)
    set_column(curve, "drawdown", drawdown(curve["equity"], settings.capital))
    set_column(curve, "return", daily_returns(curve["equity"], settings.capital))
    return Result(curve, ledger.order_summary(), signals, ledger.tables())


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
    fills = result.orders if result.ledger is None else result.ledger.fills
    fill_dates = pd.to_datetime(fills["fill_date"])
    fills = fills.loc[fill_dates.between(window["date"].iloc[0], window["date"].iloc[-1])]
    turnover = (fills["quantity"] * fills["fill_price"]).sum() / window["equity"].mean()
    return {
        "Net return": net,
        "Benchmark return": window["benchmark"].iloc[-1] / benchmark_baseline - 1,
        "Annualized return": (1 + net) ** (252 / len(window)) - 1 if len(window) >= 2 else np.nan,
        "Annualized volatility": standard_deviation * np.sqrt(252),
        "Sharpe ratio": returns.mean() / standard_deviation * np.sqrt(252) if standard_deviation > 0 else np.nan,
        "Max drawdown": drawdown(window["equity"], baseline).min(),
        "Turnover": turnover,
        "Trading costs": fills["fee"].sum() + fills["slippage"].sum(),
        "Net realized P&L": fills["realized_pnl"].sum(),
        "Fills": len(fills),
    }
