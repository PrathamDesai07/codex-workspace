# Quant Workbench

A local Python workbench for testing a long-only strategy on one symbol of daily bars. The app opens with a synthetic moving-average example.

## Run locally

From the repository, run with uv (which can fetch Python 3.12):

```powershell
uv run --no-project --python 3.12 --with-requirements requirements.txt streamlit run app.py
```

Or use an existing Python 3.12 installation:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m streamlit run app.py
```

On macOS or Linux, use `.venv/bin/python` in place of the Windows executable. Streamlit opens at [localhost:8501](http://localhost:8501). The app binds to loopback and executes the strategy editor's Python with the local user's permissions. Run code you trust.

## Use the workbench

1. Start with the synthetic demo or import a daily-bar CSV. A file can contain multiple symbols. Each run uses one selected symbol and date range.
2. Set starting capital, fee and slippage in basis points, and the share of bars to reserve as a chronological holdout.
3. Edit the Python strategy and its JSON parameters, then select **Run & save backtest**.
4. Review equity, exposure and drawdown in **Overview**. Open **Chart & trades** to build a chart with signal overlays, select a fill marker or order, and inspect the signal that generated it.
5. Change a parameter, save another run, and open **Compare runs**. The chart overlays runs with identical bars and shows cumulative returns from their respective starting capital. The comparison table includes full-run and holdout metrics.
6. Retrieve past runs from **Experiment history**, rerun their exact inputs using the installed engine, or export a ZIP with strategy code, settings, input bars, equity, orders and signals. Snapshots are stored locally in `.workbench/history.sqlite3`.

### CSV format

```csv
date,symbol,open,high,low,close,volume
2025-01-02,ABC,100,106,98,103,124000
2025-01-03,ABC,104,108,101,105,131000
```

Uploads are limited to 5 MB. Choose a window of 2 to 10,000 daily bars for each run. Use exchange session dates in `YYYY-MM-DD` and a consistent adjustment policy for all OHLC prices. The importer checks for duplicate rows, missing values, invalid OHLC values and suspect weekday gaps. Holidays may appear as gaps. The engine uses the supplied prices and omits separate dividend, split and financing cash flows.

### Strategy interface

`on_bar(history, params)` receives read-only NumPy arrays `history.date`, `history.open`, `history.high`, `history.low`, `history.close`, and `history.volume`. They begin at the selected run's first bar and end at the current close. `params` contains the submitted JSON values.

Return `(target_fraction, chart_series)`. Use a target between 0 (cash) and 1 (fully invested). Use a dictionary of named numeric values for chart overlays or secondary panels. Return `None` as a series value to leave a gap.

### Simulation assumptions

- The portfolio starts in cash. A changed target at the close executes at the next available open using fractional shares. An unchanged target allows weights to drift. The final bar can leave a pending order unfilled.
- Fills are modeled at the next open plus adverse slippage for buys or minus adverse slippage for sells. Fees are charged on fill notional. The engine assumes sufficient liquidity for a fill and marks open positions to the close. Realized P&L uses average entry cost including entry fees.
- The benchmark buys the selected symbol at the first open without modeled costs. Sharpe uses daily returns, a zero risk-free rate, and 252 bars per year. Turnover is total fill notional divided by average marked equity in the reporting window.
- The holdout follows the development period and inherits its cash and positions. Use it after choosing strategy parameters. Opening the holdout repeatedly to tune the strategy compromises its value as an unseen sample.

## Verify

From the repository, run `python -m unittest discover -s tests -v` using the environment containing the dependencies.
