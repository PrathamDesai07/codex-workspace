"""Measure a single instruction's effect on the full, re-simulated book."""

from workbench._frame cimport set_column

from dataclasses import replace
import json

import pandas as pd

from workbench.portfolio.bundles import PortfolioBundle, replay_differences
from workbench.portfolio.debugger import compare_portfolios
from workbench.portfolio.engine import DecisionEdit, run_portfolio


def contributions(run):
    terminal = run.positions.loc[run.positions.date == run.equity.date.iloc[-1]]
    marked = terminal.set_index("symbol").market_value.astype(float)
    cash_flows = run.fills.groupby("symbol").cash_change.sum().astype(float)
    return marked.add(cash_flows, fill_value=0.0)


def decision_replay(bundle: PortfolioBundle, edit: DecisionEdit) -> dict:
    differences = replay_differences(bundle)
    if differences:
        raise ValueError("Saved baseline did not reproduce: " + ", ".join(differences))
    changed = run_portfolio(bundle.bars, bundle.files["strategy.py"].decode(),
                            json.loads(bundle.files["parameters.json"]), bundle.settings, edit=edit)
    baseline = bundle.result
    trace = compare_portfolios(bundle, replace(bundle, result=changed))
    selected = edit.date.date().isoformat()
    downstream = []
    for event in trace["differences"]:
        if event["event"] not in {"Order attempt", "Target change", "Superseded target", "Pending at end"}:
            continue
        origins = [(record.get("signal_date", event["date"]), event["symbol"])
                   for record in (event["baseline"], event["candidate"]) if record]
        if any(key != (selected, edit.symbol) for key in origins):
            downstream.append(event)

    capital = bundle.settings.capital
    by_symbol = pd.concat([contributions(baseline).rename("baseline"), contributions(changed).rename("edited")],
                          axis=1).fillna(0.0)
    set_column(by_symbol, "decision_value", by_symbol.baseline - by_symbol.edited)
    curve = pd.concat([run.equity.set_index("date").equity.rename(label)
                       for label, run in (("baseline", baseline), ("edited", changed))], axis=1)
    curve.index = curve.index.strftime("%Y-%m-%d")
    base_pnl, edited_pnl = (float(curve[label].iloc[-1] - capital) for label in ("baseline", "edited"))
    return {
        "currency": bundle.settings.currency, "inputs": bundle.manifest["sha256"],
        "decision": {"date": selected, "symbol": edit.symbol, "action": edit.action,
                     "target": edit.target if edit.action == "resize" else None,
                     "extra_sessions": edit.extra_sessions if edit.action == "delay" else 0},
        "baseline_net_pnl": base_pnl, "edited_net_pnl": edited_pnl, "decision_value": base_pnl - edited_pnl,
        "baseline_max_drawdown": float(baseline.equity.drawdown.min()),
        "edited_max_drawdown": float(changed.equity.drawdown.min()),
        "first_downstream_order": next(iter(downstream), None),
        "changed_order_events": downstream, "first_difference": trace["first_difference"],
        "symbol_pnl": by_symbol.rename_axis("symbol").reset_index().to_dict("records"),
        "equity": curve.reset_index().to_dict("records"),
    }
