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

## Run and replay from the command line

Use the same Python environment as the app. For the synthetic moving-average example, the CLI uses the same capital, fees, slippage and holdout share as Streamlit.

```sh
python -m workbench run --out demo.zip
python -m workbench replay demo.zip
```

For your own bars, pass `--csv prices.csv` and add `--symbol ABC` when the CSV contains multiple symbols. Use `--start` and `--end` to select an inclusive date range. Use `--strategy strategy.py` for a local strategy and `--params parameters.json` for its JSON parameters. Run `python -m workbench run --help` for execution settings.

Replay also accepts ZIPs downloaded from Streamlit. It reruns the bundled strategy on the bundled bars and compares the exported tables. New bundles include input and result checksums and Python, NumPy and pandas versions. Run and replay only strategy code and bundles you trust. Strategies using randomness or external state must control those dependencies for an exact replay.

Each new export includes the execution ledger. `order_ledger.csv` records the signal session, attempted execution session, requested quantity, unfilled quantity and status. `fills.csv` records executed quantities, prices and costs with the originating order ID. `cash.csv` records starting capital and cash changes linked to fill IDs. `positions.csv` records each close's marked position and unrealized P&L. The existing `orders.csv` is a summary for the daily model, which allows up to one fill per order.

## Select on validation, then evaluate on test

Save the following as `grid.json`. Each parameter maps to the list of values to try. The sweep uses every combination and merges it with the base strategy parameters.

```json
{"fast": [10, 20], "slow": [40, 60]}
```

```sh
python -m workbench select --grid grid.json --train-end 2023-06-30 --validation-end 2024-06-28 --out selection.json
python -m workbench evaluate selection.json --out test.zip
python -m workbench replay test.zip
```

The boundary dates are inclusive. Selection gives strategy callbacks only the training and validation bars, scores candidates by validation net return after costs, and records every trial. Ties go to the first candidate in grid order. The final test starts on the first session after validation. Evaluation runs only the saved candidate and carries its prior cash and positions into the test window. For your own data, pass the CSV to both commands. Evaluation checks that the selected symbol, dates and bars match the saved selection.

Keep the selection file as the record of the chosen strategy before opening test results. Use fresh test data for a new selection after inspecting a final test.

### Strategy interface

`on_bar(history, params)` receives read-only NumPy arrays `history.date`, `history.open`, `history.high`, `history.low`, `history.close`, and `history.volume`. They begin at the selected run's first bar and end at the current close. `params` contains the submitted JSON values.

Return `(target_fraction, chart_series)`. Use a target between 0 (cash) and 1 (fully invested). Use a dictionary of named numeric values for chart overlays or secondary panels. Return `None` as a series value to leave a gap.

### Simulation assumptions

- The portfolio starts in cash. A changed target at the close executes at the next available open using fractional shares. An unchanged target allows weights to drift. The final bar can leave a pending order unfilled.
- Fills are modeled at the next open plus adverse slippage for buys or minus adverse slippage for sells. Fees are charged on fill notional. The default model assumes sufficient liquidity and marks open positions to the close. Realized P&L uses average entry cost including entry fees.
- To cap liquidity, set **Max fill (% of signal-day volume)** in Streamlit or pass `--max-volume-share 0.10` to `run` or `select` for a 10% cap. The model uses the known volume of the signal session as a proxy for next-open liquidity. A partial fill expires the remainder at that open. A zero cap rejects the order. A later attempt requires a newly changed target.
- The benchmark buys the selected symbol at the first open without modeled costs. Sharpe uses daily returns, a zero risk-free rate, and 252 bars per year. Turnover is total fill notional divided by average marked equity in the reporting window.
- The holdout follows the development period and inherits its cash and positions. Use it after choosing strategy parameters. Opening the holdout repeatedly to tune the strategy compromises its value as an unseen sample.

## Verify

From the repository, run `python -m unittest discover -s tests -v` using the environment containing the dependencies.
