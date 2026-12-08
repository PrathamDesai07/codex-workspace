"""Executable reference portfolios for an existing single-instrument experiment."""

import pandas as pd

from workbench.engine import performance, run_backtest


def single_controls(run):
    results = {"Candidate": run.result}
    for label, weight in (("Cash (0%)", 0.), ("Buy and hold", 1.)):
        signals = pd.DataFrame({"date": run.bars.date, "target": weight})
        results[label] = run_backtest(run.bars, "", {}, run.settings, signal_table=signals)
    rows = []
    for label, result in results.items():
        for window, start in (("Full", 0), ("Holdout", run.holdout_index)):
            metrics = performance(result, run.settings, start=start)
            previous = run.settings.capital if start == 0 else result.equity.equity.iloc[start - 1]
            rows.append(dict(model=label, window=window, net_pnl=float(result.equity.equity.iloc[-1] - previous),
                             net_return=metrics["Net return"], max_drawdown=metrics["Max drawdown"],
                             costs=metrics["Trading costs"], turnover=metrics["Turnover"], fills=metrics["Fills"]))
    return pd.DataFrame(rows)
