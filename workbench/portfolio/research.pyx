"""Evaluate logged forecasts and replay portfolio capacity under explicit assumptions."""

from dataclasses import asdict, replace
from itertools import product
import json
from math import isfinite, prod

import numpy as np
import pandas as pd

from workbench.portfolio.bundles import PortfolioBundle
from workbench.portfolio.engine import run_portfolio


def forecast_outcomes(bundle: PortfolioBundle, horizon: int, cutoffs: list[float]) -> pd.DataFrame:
    """One row per logged opportunity, marked from decision close to horizon close."""
    if type(horizon) is not int or horizon < 1:
        raise ValueError("Horizon must be a positive number of instrument sessions.")
    if not all(isfinite(v) for v in cutoffs) or sorted(set(cutoffs)) != cutoffs:
        raise ValueError("Provide distinct increasing finite score cutoffs.")
    result = bundle.result
    if result.forecasts is None or result.forecasts.empty:
        raise ValueError("This run has no logged forecasts. Return (weights, scores) from on_session.")
    sessions = pd.DatetimeIndex(result.equity.date)
    orders = result.orders.set_index(["symbol", "signal_date"])
    rows = []
    instruments = {key: group for key, group in bundle.bars.groupby("symbol")}
    positions = {key: group.set_index("date").market_value for key, group in result.positions.groupby("symbol")}
    fills = {key: group.set_index("execution_date") for key, group in result.fills.groupby("symbol")}
    for symbol, opportunities in result.forecasts.groupby("symbol"):
        bars = instruments[symbol].set_index("date")
        market = positions.get(symbol, pd.Series(dtype=float)).reindex(sessions, fill_value=0.)
        cash_flow = pd.Series(0., index=sessions)
        costs = cash_flow.copy()
        if symbol in fills:
            traded = fills[symbol]
            cash_flow = traded.cash_change.reindex(sessions, fill_value=0.)
            costs = (traded.fee + traded.slippage).reindex(sessions, fill_value=0.)
        net = market + cash_flow.cumsum()
        cost_sum = costs.cumsum()
        log_variance = np.log(bars.close).diff().pow(2).fillna(0).cumsum()
        for opportunity in opportunities.itertuples(index=False):
            date = opportunity.date
            key = (symbol, date)
            status = orders.at[key, "status"] if key in orders.index else "No target change"
            start = bars.index.searchsorted(date, side="right") - 1
            stop = start + horizon
            row = dict(date=date, symbol=symbol, score=opportunity.score,
                       bucket=int(np.searchsorted(cutoffs, opportunity.score, side="right")) + 1,
                       order_status=status, price_as_of=bars.index[start], outcome_date=pd.NaT,
                       forward_return=np.nan, realized_variance=np.nan, net_pnl=np.nan, costs=np.nan,
                       gross_pnl=np.nan)
            if stop < len(bars):
                end = bars.index[stop]
                pnl = net[end] - net[date]
                cost = cost_sum[end] - cost_sum[date]
                row.update(outcome_date=end, forward_return=bars.close.iloc[stop] / bars.close.iloc[start] - 1.,
                           realized_variance=log_variance.iloc[stop] - log_variance.iloc[start],
                           net_pnl=pnl, costs=cost, gross_pnl=pnl + cost)
            rows.append(row)
    return pd.DataFrame(rows).sort_values(["date", "symbol"]).reset_index(drop=True)


def forecast_summary(outcomes, target=None):
    summary = outcomes.groupby("bucket").agg(opportunities=("score", "size"), matured=("outcome_date", "count"),
        mean_score=("score", "mean"), mean_forward_return=("forward_return", "mean"),
        mean_realized_variance=("realized_variance", "mean"), mean_gross_pnl=("gross_pnl", "mean"),
        mean_costs=("costs", "mean"), mean_net_pnl=("net_pnl", "mean"))
    if target is not None:
        if target not in {"forward_return", "realized_variance"}:
            raise ValueError("Calibration requires return or realized variance forecasts in matching units.")
        matured = outcomes.dropna(subset=[target])
        error = matured.score - matured[target]
        measured = matured.assign(error=error, abs_error=error.abs(), squared_error=error**2)
        calibration = measured.groupby("bucket").agg(mean_matured_forecast=("score", "mean"),
            forecast_bias=("error", "mean"), mae=("abs_error", "mean"), mse=("squared_error", "mean"))
        calibration["rmse"] = np.sqrt(calibration.pop("mse"))
        summary = summary.join(calibration)
    return summary.reset_index()


def capacity_sweep(bundle: PortfolioBundle, grid: dict) -> pd.DataFrame:
    fields = {"capital", "max_volume_share", "fee_bps", "slippage_bps", "execution_delay_sessions"}
    if not isinstance(grid, dict) or not grid or set(grid) - fields or any(not isinstance(v, list) or not v for v in grid.values()):
        raise ValueError(f"Supply nonempty arrays for settings drawn from {sorted(fields)}.")
    if prod(map(len, grid.values())) > 64:
        raise ValueError("Choose at most 64 capacity scenarios.")
    code = bundle.files["strategy.py"].decode()
    params = json.loads(bundle.files["parameters.json"])
    rows = []
    opens = bundle.bars.set_index(["date", "symbol"]).open
    for values in product(*grid.values()):
        settings = replace(bundle.settings, **dict(zip(grid, values, strict=True)))
        run = run_portfolio(bundle.bars, code, params, settings)
        traded = run.orders.dropna(subset=["execution_date"])
        # Compare notional across instruments with different price levels and units.
        prices = opens.reindex(pd.MultiIndex.from_arrays([traded.execution_date, traded.symbol])).to_numpy()
        requested = float(np.dot(traded.requested_quantity.to_numpy(dtype=float), prices))
        filled = float(np.dot(traded.filled_quantity.to_numpy(dtype=float), prices))
        limited = traded[traded.status.isin(["Rejected", "Partially filled"])]
        first = limited.sort_values(["execution_date", "symbol"]).head(1)
        rows.append({**asdict(settings), "net_return": run.equity.equity.iloc[-1] / settings.capital - 1,
                     "net_pnl": run.equity.equity.iloc[-1] - settings.capital,
                     "first_limited_date": "" if first.empty else first.iloc[0].execution_date.date().isoformat(),
                     "first_limited_symbol": "" if first.empty else first.iloc[0].symbol,
                     "first_limit_reason": "" if first.empty else first.iloc[0].reason,
                     "drawdown": run.equity.drawdown.min(), "requested_notional": requested,
                     "filled_notional": filled, "fill_rate": filled / requested if requested else np.nan,
                     "fees": run.fills.fee.sum(), "slippage": run.fills.slippage.sum(),
                     "superseded_orders": int(run.orders.status.eq("Superseded").sum()),
                     "pending_at_end": int(run.orders.status.eq("Unfilled").sum()),
                     "limited_orders": len(limited), "limited_symbols": ", ".join(sorted(set(limited.symbol)))})
    return pd.DataFrame(rows).sort_values("capital", kind="stable").reset_index(drop=True)
