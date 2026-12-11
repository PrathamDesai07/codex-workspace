# Experiment replay, validation, and comparison

Run commands from the repository root.

## Run and replay

Use the same Python environment as the app. For the synthetic moving-average example, the CLI uses the same capital, fees, slippage and holdout share as Streamlit.

```sh
python -m workbench run --out demo.zip
python -m workbench replay demo.zip
```

For your own bars, pass `--csv prices.csv` and add `--symbol ABC` when the CSV contains multiple symbols. Use `--start` and `--end` to select an inclusive date range. Use `--strategy strategy.py` for a local strategy and `--params parameters.json` for its JSON parameters. Run `python -m workbench run --help` for execution settings.

Replay also accepts ZIPs downloaded from Streamlit. It reruns the bundled strategy on the bundled bars and compares the exported tables. New bundles include input and result checksums and Python, NumPy and pandas versions. Run and replay only strategy code and bundles you trust. Strategies using randomness or external state must control those dependencies for an exact replay.

Each new export includes the execution ledger. `order_ledger.csv` records the signal session, attempted execution session, requested quantity, unfilled quantity and status. `fills.csv` records executed quantities, prices and costs with the originating order ID. `cash.csv` records starting capital and cash changes linked to fill IDs. `positions.csv` records each close's marked position and unrealized P&L. The existing `orders.csv` is a summary for the daily model, which allows up to one fill per order.

## Select on validation, then evaluate on test

The [selection grid](../examples/selection-grid.json) supplies a moving-average example. Each parameter maps to the list of values to try. The sweep uses every combination and merges it with the base strategy parameters.

```sh
python -m workbench select --grid examples/selection-grid.json --train-end 2023-06-30 --validation-end 2024-06-28 --out selection.json
python -m workbench evaluate selection.json --out test.zip
python -m workbench replay test.zip
```

The boundary dates are inclusive. Selection gives strategy callbacks only the training and validation bars, scores candidates by validation net return after costs, and records every trial. Ties go to the first candidate in grid order. The final test starts on the first session after validation. Evaluation runs only the saved candidate and carries its prior cash and positions into the test window. For your own data, pass the CSV to both commands. Evaluation checks that the selected symbol, dates and bars match the saved selection.

Keep the selection file as the record of the chosen strategy before opening test results. Use fresh test data for a new selection after inspecting a final test.

## Walk-forward testing

In the dashboard, open **Single instrument → Evaluation → Walk-forward**. Use the sidebar to choose a symbol, date range and execution settings. The strategy editor supplies the callback and base parameters. The CLI accepts the same data, strategy, grid and execution settings.

```sh
python -m workbench walk-forward --grid examples/selection-grid.json --train-sessions 252 --validation-sessions 63 --test-sessions 63 --out walk-forward.zip
```

This example warms up each candidate on 252 daily sessions, ranks it on the next 63 by net return after costs, and uses the winner for the following 63 test sessions. Ties go to the first successful candidate in grid order. With the default rolling window, all three windows advance by 63 sessions. With `--mode expanding`, the training start stays fixed. A shorter final test window uses every remaining session. The session counts use the selected symbol's observed bars.

Set `--gap-sessions N` to leave N sessions between validation and test. Candidate ranking ends before the gap. As those bars become available, the chosen strategy can use them for signals. Earlier test sessions can enter later validation windows. To reserve a prospective holdout, end the selected data range before that holdout.

The test account starts in cash. Each winner can submit its first target at the close immediately before its test window, using only history through that close. A one-session delay executes at the next open. At a fold boundary, cash, holdings, cost basis and outstanding orders carry forward. Fees, slippage and signal-day volume limits apply throughout. Candidate warm-up portfolios never fund the test account. Aggregate return and drawdown are calculated from this single account. The benchmark is frictionless buy-and-hold measured from the close before the first test session.

The ZIP includes the selected bars, fold dates, winning parameters, validation and test returns, the daily out-of-sample equity curve, decision targets and execution ledgers. The JSON manifest records the strategy source, grid, settings, data fingerprint, software versions and every candidate's validation metrics or error. In `signals.csv`, each decision date is the close before the session assigned to its fold. In `equity.csv`, each date is the test session's closing mark.

## Compare a candidate with a baseline

In Streamlit, save both runs and open **Compare runs**. The CLI can compare two experiment ZIPs, including exports from Streamlit.

```sh
python -m workbench compare candidate.zip baseline.zip --out comparison.zip
```

The default window is the overlap of the two holdouts. Use `--window full` to compare the overlap of both complete runs. A comparison requires the same symbol and identical market bars on every session in the selected overlap. Different input histories, holdout boundaries, engine versions and execution settings are flagged. Starting positions carry into the comparison from each original run.

Each daily difference is the candidate's net return minus the baseline's. The cumulative difference subtracts the two compounded returns over the matched period. The 95% percentile interval estimates the uncertainty of the **mean daily difference** using circular blocks of matched sessions. The report records the seed, resamples and effective block size. Short windows use at least two blocks when possible and a one-session window omits the interval. The concentration view sums the daily gaps after dropping the largest positive or least-negative sessions, so its total is additive.

The cost table adds recorded fees and slippage back to net P&L to show P&L before those costs on the same fills. The break-even cost is the additional fee in basis points of filled notional that would exhaust positive net P&L, with zero headroom on losing runs. Use `--extra-fee-bps 5` to **rerun both trusted strategies** with five additional basis points per fill, including any effects on sizing and fills. A comparison without this option uses saved results and does not execute strategy code.

The comparison ZIP contains `comparison.json` with the matching criteria, run IDs, input fingerprints, parameters for the bootstrap, and the results. It also includes `daily.csv` with daily returns, costs, and differences. Keep the two original run exports to reproduce the comparison.

The comparison ZIP and the dashboard's **Research evidence** panel include the candidate's selected parameters, recorded selection fingerprint, objective, split dates, count of attempted and failed grid trials, matched-window P&L for both strategies, the interval for their mean daily return difference, and the sum of daily return differences after removing the strongest sessions. Missing trial counts indicate that the candidate has no recorded selection grid. The chosen comparison window is recorded alongside these fields.

## Stress execution assumptions

Open **Compare runs → Matched execution scenarios** or use the CLI with two trusted experiment bundles.

```sh
python -m workbench scenarios candidate.zip baseline.zip --grid examples/execution-grid.json --out scenarios.zip
```

The [execution grid](../examples/execution-grid.json) varies fees, slippage, participation, and delay.

The runner uses each combination of the supplied values, up to 32, as absolute settings for both strategies. It regenerates each strategy's signals once on its saved history, then replays those signals from the saved starting capital in each scenario. Results use identical market bars in the common holdout by default, or the full overlap with `--window full`. Compare the signed return gap, net P&L, drawdown, filled notional, and share fill rate. The fill rate divides filled shares by requested shares on attempted orders and excludes signals whose execution falls beyond the data. Save both source bundles to reproduce the replay. Exact reproduction requires deterministic strategies and a compatible runtime.

A delay of 1 fills at the next open. A delay of 2 skips one open. Each changed target keeps its scheduled open even if a newer signal arrives, and pending targets beyond the data are recorded as unfilled. The optional volume cap uses the original signal session's volume. Set `--execution-delay-sessions` on `run` or `select` to use the same timing in a standalone experiment.

The export includes the grid, matched-window fingerprint, source run fingerprints, and CSVs for scenario metrics, daily paired results and exposure, orders, and fills. Link orders and fills using scenario ID, role, and order ID.
