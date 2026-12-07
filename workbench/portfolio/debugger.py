"""Align saved daily portfolio events by economic identity across two runs."""

from dataclasses import asdict
from math import isclose
from numbers import Real

import pandas as pd

from workbench.portfolio.bundles import PortfolioBundle

PHASES = ("Open price", "Order attempt", "Fill", "Closed bar", "Position mark",
          "Account close", "Forecast", "Target change", "Superseded target", "Pending at end")


def _events(result, bars=None) -> dict:
    events = {}

    def add(date, phase, symbol, **record):
        events[(date.date().isoformat(), PHASES.index(phase), symbol)] = {
            field: None if pd.isna(value) or value == "" else value for field, value in record.items()
        }

    if bars is not None:
        for bar in bars.itertuples(index=False):
            add(bar.date, "Open price", bar.symbol, open=bar.open)
            add(bar.date, "Closed bar", bar.symbol, high=bar.high, low=bar.low, close=bar.close, volume=bar.volume)
    orders = result.orders
    by_id = orders.set_index("id")["signal_date"].to_dict()
    next_signal = orders.groupby("symbol")["signal_date"].shift(-1)
    end = result.equity.date.max()
    for row, replacement in zip(orders.itertuples(index=False), next_signal, strict=True):
        signal = row.signal_date.date().isoformat()
        add(row.signal_date, "Target change", row.symbol, target=row.target, known_volume=row.known_volume)
        if pd.notna(row.execution_date):
            add(row.execution_date, "Order attempt", row.symbol, signal_date=signal, side=row.side,
                requested=row.requested_quantity, filled=row.filled_quantity, status=row.status, reason=row.reason)
        elif row.status == "Superseded":
            add(replacement, "Superseded target", row.symbol, signal_date=signal)
        else:
            add(end, "Pending at end", row.symbol, signal_date=signal, status=row.status)
    for fill in result.fills.itertuples(index=False):
        add(fill.execution_date, "Fill", fill.symbol, signal_date=by_id[fill.order_id].date().isoformat(),
            side=fill.side, quantity=fill.quantity, price=fill.price, fee=fill.fee, slippage=fill.slippage,
            cash_change=fill.cash_change, cash_after=fill.cash_after)
    if bars is None:
        return events
    for pos in result.positions.itertuples(index=False):
        add(pos.date, "Position mark", pos.symbol, quantity=pos.quantity, price=pos.price,
            marked_on=pos.marked_on.date().isoformat(), market_value=pos.market_value)
    for row in result.equity.itertuples(index=False):
        add(row.date, "Account close", "", cash=row.cash, market_value=row.market_value, equity=row.equity)
    if result.forecasts is not None:
        for row in result.forecasts.itertuples(index=False):
            add(row.date, "Forecast", row.symbol, score=row.score)
    return events


def _same(left, right) -> bool:
    if isinstance(left, Real) and isinstance(right, Real):
        return isclose(left, right, abs_tol=1e-10, rel_tol=1e-12)
    return left == right


def _differences(left, right):
    for key in sorted(left.keys() | right.keys()):
        before, after = left.get(key), right.get(key)
        fields = sorted(set(before or {}) | set(after or {}))
        changed = [field for field in fields if not _same((before or {}).get(field), (after or {}).get(field))]
        if changed:
            date, phase, symbol = key
            yield dict(date=date, event=PHASES[phase], symbol=symbol, changed=changed,
                       baseline=before, candidate=after)


def first_order_difference(baseline, candidate):
    return next(_differences(_events(baseline), _events(candidate)), None)


def compare_portfolios(baseline: PortfolioBundle, candidate: PortfolioBundle) -> dict:
    """Compare observed events. Settings and source changes are reported separately."""
    a, b = asdict(baseline.settings), asdict(candidate.settings)
    settings = {name: [a[name], b[name]] for name in a if a[name] != b[name]}
    fingerprints = [run.manifest["sha256"] for run in (baseline, candidate)]
    inputs = [name for name in ("strategy.py", "parameters.json", "bars.csv")
              if fingerprints[0][name] != fingerprints[1][name]]
    differences = list(_differences(_events(baseline.result, baseline.bars),
                                    _events(candidate.result, candidate.bars)))
    return {"settings": settings, "changed_inputs": inputs, "first_difference": next(iter(differences), None),
            "differences": differences}
