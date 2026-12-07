"""Matched signal and sizing experiments with executable controls and variance benchmarks."""

from dataclasses import asdict, dataclass
from hashlib import sha256
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np
import pandas as pd

from workbench.data import sample_data
from workbench.portfolio.baseline_models import ARMS, DEFAULT_COMPONENTS, BaselinePlan, policy_source
from workbench.portfolio.bundles import export_portfolio, json_bytes
from workbench.portfolio.debugger import first_order_difference
from workbench.portfolio.engine import PortfolioResult, PortfolioSettings, run_portfolio


def demo_bars():
    """Disjoint price paths from the built-in synthetic fixture on a common calendar."""
    source = sample_data().bars
    parts = []
    for i, symbol in enumerate(("DEMO-A", "DEMO-B", "DEMO-C")):
        part = source.iloc[i * 160:(i + 1) * 160].copy()
        part["date"] = source.date.iloc[:160].to_numpy()
        part["symbol"] = symbol
        parts.append(part)
    return pd.concat(parts).sort_values(["date", "symbol"]).reset_index(drop=True)


def variance_comparison(bars, plan, first_decision):
    horizon = plan.variance_horizon
    lookback = plan.vol_lookback
    tables = []
    for symbol, group in bars.groupby("symbol", sort=True):
        close = group.set_index("date").close
        squared = np.log(close).diff().pow(2)
        trailing = squared.rolling(lookback).mean()
        if len(close) <= lookback:
            continue
        # Initialize EWMA at exactly the same mean as the persistence forecast.
        innovations = squared.iloc[lookback:].copy()
        innovations.iloc[0] = trailing.iloc[lookback]
        ewma = innovations.ewm(alpha=1 - plan.ewma_decay, adjust=False).mean()
        outcome = squared.rolling(horizon).sum().shift(-horizon)
        table = pd.DataFrame({"symbol": symbol, "persistence": horizon * trailing, "ewma": horizon * ewma,
                              "realized": outcome, "outcome_date": close.index.to_series().shift(-horizon)})
        table = table.iloc[max(plan.slow, lookback + 1) - 1:]
        tables.append(table.loc[table.index >= first_decision].reset_index())
    rows = pd.concat(tables, ignore_index=True).sort_values(["date", "symbol"]).reset_index(drop=True)
    paired = rows.dropna(subset=["persistence", "ewma", "realized"])
    metrics = []
    for model in ("persistence", "ewma"):
        row = dict(model=model, forecasts=len(rows), matured=len(paired), bias=None, mae=None, rmse=None,
                   mean_qlike=None, qlike_forecasts_floored=0)
        if not paired.empty:
            error = paired[model] - paired.realized
            positive = paired[model].clip(lower=1e-12)
            row.update(bias=float(error.mean()), mae=float(error.abs().mean()), rmse=float(np.sqrt((error**2).mean())),
                       mean_qlike=float((np.log(positive) + paired.realized / positive).mean()),
                       qlike_forecasts_floored=int((paired[model] < 1e-12).sum()))
        metrics.append(row)
    return rows, metrics


def run_metrics(result, first, capital):
    equity = result.equity.loc[result.equity.date >= first]
    prior = result.equity.loc[result.equity.date < first, "equity"]
    opening = float(prior.iloc[-1]) if len(prior) else capital
    fills = result.fills.loc[pd.to_datetime(result.fills.execution_date) >= first]
    orders = result.orders.loc[pd.to_datetime(result.orders.signal_date) >= first]
    traded = fills.price.mul(fills.quantity).sum()
    peak = equity.equity.cummax().clip(lower=opening)
    return dict(starting_equity=opening, net_pnl=float(equity.equity.iloc[-1] - opening),
                net_return=float(equity.equity.iloc[-1] / opening - 1),
                mean_exposure=float((equity.market_value / equity.equity).mean()),
                turnover=float(traded / equity.equity.mean()), max_drawdown=float((equity.equity / peak - 1).min()),
                fees=float(fills.fee.sum()), slippage=float(fills.slippage.sum()), orders=len(orders), fills=len(fills))


@dataclass
class BaselineComparison:
    summary: dict
    daily: pd.DataFrame
    forecasts: pd.DataFrame
    runs: dict[str, PortfolioResult]
    sources: dict[str, str]
    bars: pd.DataFrame
    settings: PortfolioSettings
    plan: BaselinePlan
    components: str

    def export(self):
        out = BytesIO()
        with ZipFile(out, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("summary.json", json_bytes(self.summary))
            archive.writestr("plan.json", json_bytes(asdict(self.plan)))
            archive.writestr("components.py", self.components)
            archive.writestr("equity.csv", self.daily.to_csv(index=False))
            archive.writestr("variance.csv", self.forecasts.to_csv(index=False))
            for arm, run in self.runs.items():
                data = export_portfolio(self.bars, self.sources[arm], self.plan.strategy_parameters(), self.settings, run)
                archive.writestr(f"runs/{arm}.zip", data)
        return out.getvalue()


def compare_baselines(bars, settings, plan=BaselinePlan(), components=DEFAULT_COMPONENTS, *, saved=None):
    params = plan.strategy_parameters()
    ready = bars.groupby("symbol").cumcount() + 1 >= params["min_bars"]
    if not ready.any():
        raise ValueError(f"At least one instrument needs {params['min_bars']} observed bars for this plan.")
    threshold = bars.loc[ready, "date"].min()
    if plan.start:
        threshold = max(threshold, pd.Timestamp(plan.start))
    dates = bars.loc[bars.date >= threshold, "date"]
    if dates.empty:
        raise ValueError("No portfolio decisions fall on or after the requested start.")
    first = dates.iloc[0]
    sources = {arm: policy_source(arm, components) for arm in ARMS}
    runs = {arm: run_portfolio(bars, code, params, settings) for arm, code in sources.items()}
    metrics = {arm: run_metrics(run, first, settings.capital) for arm, run in runs.items()}
    pnl = {arm: row["net_pnl"] for arm, row in metrics.items()}
    signal = pnl["signal_equal"] - pnl["passive_equal"]
    sizing = pnl["passive_sizing"] - pnl["passive_equal"]
    combined = pnl["full"] - pnl["passive_equal"]
    comparisons = [("passive_equal", "signal_equal"), ("passive_equal", "passive_sizing"),
                   ("signal_equal", "full"), ("passive_sizing", "full"), ("passive_equal", "full"),
                   ("buy_hold", "passive_equal")]
    differences = [dict(baseline=a, candidate=b, first=first_order_difference(runs[a], runs[b]))
                   for a, b in comparisons]
    daily = pd.concat({arm: run.equity.set_index("date").equity for arm, run in runs.items()}, axis=1)
    forecasts, calibration = variance_comparison(bars, plan, first)
    summary = dict(version=1, settings=asdict(settings), plan=asdict(plan), labels=ARMS, metrics=metrics,
                   first_decision=first.date().isoformat(), end=dates.iloc[-1].date().isoformat(),
                   sessions=int(dates.nunique()), cash_rate=0., components_sha256=sha256(components.encode()).hexdigest(),
                   bars_sha256=sha256(bars.to_csv(index=False).encode()).hexdigest(),
                   pnl_effects=dict(signal_at_equal_weight=signal, sizing_under_passive=sizing,
                                    interaction=combined - signal - sizing, full_minus_passive_equal=combined),
                   first_order_differences=differences, variance=calibration)
    if saved is not None:
        if saved.settings != settings or not saved.bars.equals(bars):
            raise ValueError("The archived reference must use the same bars and account settings.")
        summary["archived_strategy"] = dict(metrics=run_metrics(saved.result, first, settings.capital),
                                            input_hashes=saved.manifest["sha256"])
    return BaselineComparison(summary, daily.loc[first:].reset_index(), forecasts, runs, sources, bars,
                              settings, plan, components)
