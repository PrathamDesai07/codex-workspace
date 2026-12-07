# Quant Workbench

A local Python workbench for daily strategy research. Run single-instrument experiments with matched comparisons, or simulate a long-only portfolio with shared cash across instruments.

## Investigate a backtest

Open **Research tools → Backtest debugger** to inspect the preloaded volume-cap example or compare two portfolio ZIPs. The research tools also cover forecast outcomes, portfolio capacity, point-in-time observations, paper execution reconciliation, registered selection trials, and four portable engine conformance cases. [Examples and CLI reference](docs/portfolio-research.md)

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

## Run a multi-instrument portfolio

In the dashboard choose **Backtest mode → Portfolio** and upload a daily bars CSV. From the CLI:

```sh
python -m workbench portfolio --csv instruments.csv --currency USD --out portfolio.zip
python -m workbench portfolio-replay portfolio.zip
```

Use the daily bars schema below and give each instrument a unique identifier, such as `XNYS:SPY` or `XTKS:1306`. The engine accepts distinct calendars by using the union of supplied session dates. Use an account currency for the entire input. Convert instruments into that currency before import, with point-in-time conversion rates appropriate for each bar field. The currency setting labels the account and export.

The default strategy targets equal weights across observed instruments when the set changes. Pass `--strategy strategy.py` to supply your own allocation rule and `--params params.json` for its parameters:

```python
def on_session(history, params):
    target = params["weights"]
    return {symbol: target[symbol] for symbol in history if symbol in target}
```

`history` maps each instrument that has started trading to read-only OHLCV arrays through its latest available close. Return nonnegative weights that sum to at most 1. Omitted instruments target zero. Unchanged weights drift with the market. By default, a target change is eligible at that instrument's next available open. The portfolio CLI supports longer delays with `--execution-delay-sessions`. A newer target replaces a pending one before that open.

The daily model values the portfolio at available opens and uses the latest close for instruments without a bar on that date. It sizes the orders from that common valuation, books sells before buys, and scales eligible buys proportionally if cash is limited. Fees and adverse slippage apply per fill. `--max-volume-share` caps each fill using the last volume observed for that instrument when its target was issued. Any remaining quantity expires after the attempt. Positions carry their last close between bars, with the price date recorded as `marked_on`.

Portfolio bundles record the strategy, settings, parameters, bars, equity, order attempts, fills, and position marks. Replay checks the file hashes and recomputes the tables from the embedded inputs. Use deterministic strategies and a compatible runtime for byte-for-byte replay. The portfolio model uses date-level execution batches, cash settlement at the modeled open, and fractional units. Intraday venue ordering, FX conversion, margin, short positions, and derivatives require additional execution models.

### CSV format

```csv
date,symbol,open,high,low,close,volume
2025-01-02,ABC,100,106,98,103,124000
2025-01-03,ABC,104,108,101,105,131000
```

Uploads are limited to 5 MB. Choose a window of 2 to 10,000 daily bars for each run. Use exchange session dates in `YYYY-MM-DD` and a consistent adjustment policy for all OHLC prices. The importer checks for duplicate rows, missing values, invalid OHLC values and suspect weekday gaps. Holidays may appear as gaps. The engine uses the supplied prices and omits separate dividend, split and financing cash flows.

## Inspect position episodes

Open **Trade Diagnostics** to see maximum adverse excursion (MAE), maximum favorable excursion (MFE) and net P&L for each position episode. An episode starts when the position moves from cash into shares and closes when the last shares are sold. Changes in size and partial exits belong to the same episode. An open episode ends at its latest recorded close and shows marked P&L.

The P&L path uses recorded cash, shares, fill prices and closes while invested. MAE is the largest marked loss and MFE is the largest marked gain, each floored at zero. A position closed at the open uses the exit fill and excludes that session's later prices. The chart supports account currency and basis points of the first entry fill's notional. That denominator stays fixed when a position scales in or out.

Select an excursion point or choose an episode from the list to inspect its price, fills and net P&L path. **Export filtered episodes** downloads the visible summary, observed path points and linked fills as CSVs with a run manifest. Diagnostics read saved results, including older snapshots that store fills in the order summary.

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

## Compare a candidate with a baseline

In Streamlit, save both runs and open **Compare runs**. The CLI can compare two experiment ZIPs, including exports from Streamlit.

```sh
python -m workbench compare candidate.zip baseline.zip --out comparison.zip
```

The default window is the overlap of the two holdouts. Use `--window full` to compare the overlap of both complete runs. A comparison requires the same symbol and identical market bars on every session in the selected overlap. Different input histories, holdout boundaries, engine versions and execution settings are flagged. Starting positions carry into the comparison from each original run.

Each daily difference is the candidate's net return minus the baseline's. The cumulative difference subtracts the two compounded returns over the matched period. The 95% percentile interval estimates the uncertainty of the **mean daily difference** using circular blocks of matched sessions. The report records the seed, resamples and effective block size. Short windows use at least two blocks when possible and a one-session window omits the interval. The concentration view sums the daily gaps after dropping the largest positive or least-negative sessions, so its total is additive.

The cost table adds recorded fees and slippage back to net P&L to show P&L before those costs on the same fills. The break-even cost is the additional fee in basis points of filled notional that would exhaust positive net P&L, with zero headroom on losing runs. Use `--extra-fee-bps 5` to **rerun both trusted strategies** with five additional basis points per fill, including any effects on sizing and fills. A comparison without this option uses saved results and does not execute strategy code.

The comparison ZIP contains `comparison.json` with the matching criteria, run IDs, input fingerprints, parameters for the bootstrap, and the results. It also includes `daily.csv` with daily returns, costs, and differences. Keep the two original run exports to reproduce the comparison.

## Stress execution assumptions

Open **Compare runs → Matched execution scenarios** or use the CLI with two trusted experiment bundles.

```sh
python -m workbench scenarios candidate.zip baseline.zip --grid execution.json --out scenarios.zip
```

```json
{
  "fee_bps": [2, 7],
  "slippage_bps": [5, 10],
  "max_volume_share": [null, 0.1],
  "execution_delay_sessions": [1, 2]
}
```

The runner uses each combination of the supplied values, up to 32, as absolute settings for both strategies. It regenerates each strategy's signals once on its saved history, then replays those signals from the saved starting capital in each scenario. Results use identical market bars in the common holdout by default, or the full overlap with `--window full`. Compare the signed return gap, net P&L, drawdown, filled notional, and share fill rate. The fill rate divides filled shares by requested shares on attempted orders and excludes signals whose execution falls beyond the data. Save both source bundles to reproduce the replay. Exact reproduction requires deterministic strategies and a compatible runtime.

A delay of 1 fills at the next open. A delay of 2 skips one open. Each changed target keeps its scheduled open even if a newer signal arrives, and pending targets beyond the data are recorded as unfilled. The optional volume cap uses the original signal session's volume. Set `--execution-delay-sessions` on `run` or `select` to use the same timing in a standalone experiment.

The export includes the grid, matched-window fingerprint, source run fingerprints, and CSVs for scenario metrics, daily paired results and exposure, orders, and fills. Link orders and fills using scenario ID, role, and order ID.

### Strategy interface

`on_bar(history, params)` receives read-only NumPy arrays `history.date`, `history.open`, `history.high`, `history.low`, `history.close`, and `history.volume`. They begin at the selected run's first bar and end at the current close. `params` contains the submitted JSON values.

Return `(target_fraction, chart_series)`. Use a target between 0 (cash) and 1 (fully invested). Use a dictionary of named numeric values for chart overlays or secondary panels. Return `None` as a series value to leave a gap.

### Simulation assumptions

- The portfolio starts in cash. A changed target at the close executes at the configured session's open using fractional shares. The default is the next available open. An unchanged target allows weights to drift. A signal can leave a pending order unfilled at the end of the data.
- Fills are modeled at the execution open plus adverse slippage for buys or minus adverse slippage for sells. Fees are charged on fill notional. The default model assumes sufficient liquidity and marks open positions to the close. Realized P&L uses average entry cost including entry fees.
- To cap liquidity, set **Max fill (% of signal-day volume)** in Streamlit or pass `--max-volume-share 0.10` to `run` or `select` for a 10% cap. The model uses the known volume of the signal session as a proxy for liquidity at the execution open. A partial fill expires the remainder at that open. A zero cap rejects the order. A later attempt requires a newly changed target.
- The benchmark buys the selected symbol at the first open without modeled costs. Sharpe uses daily returns, a zero risk-free rate, and 252 bars per year. Turnover is total fill notional divided by average marked equity in the reporting window.
- The holdout follows the development period and inherits its cash and positions. Use it after choosing strategy parameters. Opening the holdout repeatedly to tune the strategy compromises its value as an unseen sample.

## Verify

From the repository, run `python -m unittest discover -s tests -v` using the environment containing the dependencies.
