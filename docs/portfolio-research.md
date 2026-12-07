# Portfolio research tools

Open **Research tools → Backtest debugger** in Streamlit. Two worked portfolios are preloaded. Both start with 100 USD and rotate from A to B. On January 3 the baseline buys ten units of A at 10. The candidate can buy one unit because participation is limited to half the two units of volume known at the signal. The baseline later sells A for 120 and buys six units of B. The candidate has 102 to reinvest and buys 5.1 units. B closes at 22, leaving ending equity of 132 and 112.20 respectively.

## Debug two runs

Upload two portfolio ZIPs, or generate the worked examples from the repository root.

```sh
python -m workbench conformance --bundles examples-out
python -m workbench portfolio-debug examples-out/rotation.zip examples-out/volume_cap.zip --out trace.json
```

The report lists settings and input fingerprints that differ, the first differing recorded event, and every subsequent difference with the original records side by side. Events align by session, stage and symbol. Stages cover opening prices, order attempts, fills, completed bars, position marks, closing account values, recorded forecasts, target changes, superseded targets and end-of-run pending orders. Fill records retain the originating signal date. Final execution status appears at the attempt or cancellation date. Within a daily stage, simultaneous differences are displayed in symbol order. The report shows observed divergence. Several inputs can change together.

The debugger verifies the embedded checksums and reads the recorded tables. It accepts original v1 and current v2 portfolio bundles. Replay and capacity sweeps execute the strategy embedded in a trusted bundle. Numeric comparisons in the debugger use absolute tolerance 1e-10 and relative tolerance 1e-12.

## Run engine conformance cases

`python -m workbench conformance` runs all cases and returns a nonzero exit code on a mismatch. Each case in [cases.json](../conformance/cases.json) specifies target weights for the four union-calendar sessions, expected daily cash and equity, order statuses, executed sides, fill quantities and prices, and marked positions. Inputs and expected outputs are ordinary CSV, Python and JSON files. Another engine can consume the target schedule directly. The cases cover a rotation with delayed venue availability, a capped partial fill, a superseded order on a closed venue, and proportional cash allocation to competing buys. Expected values are specified independently of the simulator.

## Connect forecasts to booked P&L

Portfolio strategies can return a pair of dictionaries, `(weights, scores)`. Log a finite numeric score for each eligible symbol, including symbols whose target stays unchanged. Returning just weights continues to work. This example records the most recent session's close-to-open move for every observed instrument.

```python
def on_session(history, params):
    scores = {s: float(h.close[-1] / h.open[-1] - 1) for s, h in history.items()}
    selected = [s for s, score in scores.items() if score > 0]
    weights = {s: 1 / len(selected) for s in selected}
    return weights, scores
```

```sh
python -m workbench forecasts examples-out/rotation.zip --horizon 1 --cutoffs 0.05 --out opportunities.csv
```

The report keeps one row per logged score, the originating order's eventual status (or `No target change`), the as-of date of the instrument's last price, and the outcome after the requested number of future instrument sessions. Unmatured rows retain blank outcomes. A score equal to a cutoff enters the upper bucket. Choose cutoffs using development data before inspecting holdout outcomes.

Forward return uses the last available close at the decision and the close at the horizon. Realized variance sums squared close-to-close log returns over those instrument sessions. Net P&L is the change in the marked instrument value plus its signed fill cash flows from just after the decision close through the horizon close. Gross P&L adds booked fees and slippage back. An existing holding can contribute P&L when a new decision makes no trade. Overlapping opportunities share P&L, so the bucket summary reports means. A score can be a rank or a forecast in specified units. Only compare its calibration to an outcome in matching units.

## Replay portfolio capacity

Save a grid such as the following in `capacity.json`.

```json
{"capital":[100,200,500],"max_volume_share":[null,0.5],"fee_bps":[2],"execution_delay_sessions":[1,2]}
```

```sh
python -m workbench capacity examples-out/rotation.zip --grid capacity.json --out capacity.csv
```

Each combination starts fresh from its own capital and calls the strategy at every close. The supported settings are capital, fee and slippage in bps, maximum share of signal-day volume, and execution delay in instrument sessions. Delay 1 uses the next available open. A new target for the same instrument supersedes a pending order. The sweep supports up to 64 combinations. A strategy can opt into a read-only closing account snapshot via `def on_session(history, params, *, account)`. It exposes `account.cash`, `account.equity`, and `account.quantities`.

Fill rate divides filled notional by requested notional at the reference opens of attempted orders. A run with no requested notional has a blank rate. Results also report pending and superseded order counts. The dashboard lets you choose a fill-rate floor and replay a selected scenario to inspect its orders. Capital sensitivity depends on the supplied volume and execution assumptions.

## Inspect point-in-time observations

```sh
python -m workbench as-of conformance/observations.csv --at 2025-01-07T09:00:00+09:00 --out asof.csv
```

Supply `source,symbol,field,observed_at,available_at,value`. Use explicit UTC offsets or Z for timestamps. Each revision keeps the original observation time and its own release time. The inspector selects the latest released revision per source, instrument, field and observation time. It labels previously released vintages and masks values for later or unknown availability. The dashboard ties the supplied cutoff to a selected portfolio decision. The daily engine records session dates, so the researcher supplies the venue clock time and revision file. This inspects the supplied series independently of the strategy's Python inputs.

## Reconcile a paper account

```sh
python -m workbench paper-reconcile examples-out/rotation.zip paper.csv --out reconciled.csv
```

The dashboard offers a simulation export in the expected CSV shape. Normalize broker records to one row for each changed target keyed by `signal_date,symbol`, using the simulation's session convention and currency. Additional columns are `target,status,execution_date,side,filled_quantity,fill_price`. Aggregate multiple same-session fills with quantity-weighted price. The daily model represents one execution attempt per target. Use Filled, Partially filled, Rejected, No trade, Superseded, or Unfilled for status, and Buy or Sell for an executed side. Preserve the originating signal date even if execution occurs later.

The report pairs matching intents, retains paper-only and simulation-only records, and identifies changed fields. The dashboard identifies the earliest differing signal date. A missing paper record can also reflect an incomplete broker export.

## Register a research study

The registry integrates with the single-instrument parameter selector and its frozen holdout evaluation. Save this plan in `plan.json`.

```json
{
  "hypothesis":"The moving-average filter improves net return over the reference strategy.",
  "baseline":"Buy and hold on the same symbol and dates",
  "primary_metric":"Net return",
  "selection_rule":"highest validation net return",
  "train_end":"2023-06-30",
  "validation_end":"2024-06-28"
}
```

```sh
python -m workbench study-init study.sqlite --plan plan.json
python -m workbench select --registry study.sqlite --grid grid.json --train-end 2023-06-30 --validation-end 2024-06-28 --out selection.json
python -m workbench evaluate selection.json --registry study.sqlite --out test.zip
python -m workbench study-log study.sqlite
```

For the example selector grid, use `{"fast":[10,20],"slow":[40,60]}`. One database stores one plan. Registered runs record the code and data fingerprints, settings, grid, every completed or failed trial, and the frozen selection. Evaluation logs holdout access before running the candidate, then records test metrics on success. The baseline field identifies the reference to use in a subsequent matched comparison. The log covers commands run with that registry. External data access falls outside its scope.
