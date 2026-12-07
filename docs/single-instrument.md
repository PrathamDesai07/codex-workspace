# Single-instrument backtests

## Run a strategy

1. Start with the synthetic demo or import a daily-bar CSV. A file can contain multiple symbols. Each run uses one selected symbol and date range.
2. Set starting capital, fee and slippage in basis points, and the share of bars to reserve as a chronological holdout.
3. Edit the Python strategy and its JSON parameters, then select **Run & save backtest**.
4. Review equity, exposure and drawdown in **Overview**. Open **Chart & trades** to build a chart with signal overlays, select a fill marker or order, and inspect the signal that generated it.
5. Change a parameter, save another run, and open **Compare runs**. The comparison matches identical bars in the shared window and plots the return difference. Expand **Individual run metrics** for full-run and holdout results.
6. Retrieve past runs from **Experiment history**, rerun their exact inputs using the installed engine, or export a ZIP with strategy code, settings, input bars, equity, orders and signals. Snapshots are stored locally in `.workbench/history.sqlite3`.

## Daily bars

```csv
date,symbol,open,high,low,close,volume
2025-01-02,ABC,100,106,98,103,124000
2025-01-03,ABC,104,108,101,105,131000
```

Uploads are limited to 5 MB. Choose a window of 2 to 10,000 daily bars for each run. Use exchange session dates in `YYYY-MM-DD` and a consistent adjustment policy for all OHLC prices. The importer checks for duplicate rows, missing values, invalid OHLC values and suspect weekday gaps. Holidays may appear as gaps. The engine uses the supplied prices and omits separate dividend, split and financing cash flows.

## Strategy interface

`on_bar(history, params)` receives read-only NumPy arrays `history.date`, `history.open`, `history.high`, `history.low`, `history.close`, and `history.volume`. They begin at the selected run's first bar and end at the current close. `params` contains the submitted JSON values.

Return `(target_fraction, chart_series)`. Use a target between 0 (cash) and 1 (fully invested). Use a dictionary of named numeric values for chart overlays or secondary panels. Return `None` as a series value to leave a gap.

## Simulation assumptions

- The portfolio starts in cash. A changed target at the close executes at the configured session's open using fractional shares. The default is the next available open. An unchanged target allows weights to drift. A signal can leave a pending order unfilled at the end of the data.
- Fills are modeled at the execution open plus adverse slippage for buys or minus adverse slippage for sells. Fees are charged on fill notional. The default model assumes sufficient liquidity and marks open positions to the close. Realized P&L uses average entry cost including entry fees.
- To cap liquidity, set **Max fill (% of signal-day volume)** in Streamlit or pass `--max-volume-share 0.10` to `run` or `select` for a 10% cap. The model uses the known volume of the signal session as a proxy for liquidity at the execution open. A partial fill expires the remainder at that open. A zero cap rejects the order. A later attempt requires a newly changed target.
- The benchmark buys the selected symbol at the first open without modeled costs. Sharpe uses daily returns, a zero risk-free rate, and 252 bars per year. Turnover is total fill notional divided by average marked equity in the reporting window.
- The holdout follows the development period and inherits its cash and positions. Use it after choosing strategy parameters. Opening the holdout repeatedly to tune the strategy compromises its value as an unseen sample.

## Inspect position episodes

Open **Trade Diagnostics** to see maximum adverse excursion (MAE), maximum favorable excursion (MFE) and net P&L for each position episode. An episode starts when the position moves from cash into shares and closes when the last shares are sold. Changes in size and partial exits belong to the same episode. An open episode ends at its latest recorded close and shows marked P&L.

The P&L path uses recorded cash, shares, fill prices and closes while invested. MAE is the largest marked loss and MFE is the largest marked gain, each floored at zero. A position closed at the open uses the exit fill and excludes that session's later prices. The chart supports account currency and basis points of the first entry fill's notional. That denominator stays fixed when a position scales in or out.

Select an excursion point or choose an episode from the list to inspect its price, fills and net P&L path. **Export filtered episodes** downloads the visible summary, observed path points and linked fills as CSVs with a run manifest. Diagnostics read saved results, including older snapshots that store fills in the order summary.

See [experiment replay and validation](experiments.md) for command-line workflows.
