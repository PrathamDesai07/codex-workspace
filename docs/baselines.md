# Compare against baselines

Open **Research tools → Compare against baselines** and run the built-in synthetic example, upload daily OHLCV in one account currency, or load an existing portfolio ZIP. The CLI produces the same report.

```sh
python -m workbench baselines --demo --out comparison.zip
python -m workbench baselines --csv bars.csv --settings account.json --plan plan.json --out market.zip
python -m workbench baselines --portfolio saved.zip --components my_models.py --out custom.zip
```

A CSV uses the standard daily portfolio schema. The demo and CSV default to 100,000 USD, a two-basis-point fee and five basis points of slippage. The optional settings JSON accepts the fields of `PortfolioSettings`. A portfolio ZIP supplies its original market data, starting capital, currency, participation cap, delay and costs.

## Four matched portfolios and two controls

| Portfolio | Selection | Sizing and execution |
|---|---|---|
| Passive · scheduled equal weight | All eligible assets | Return to equal weights on the schedule. |
| Signal · equal weight | Selected by the signal | Equal weight across active assets on the same schedule. |
| Passive · selected sizing | All eligible assets | Apply the sizing callback to the entire eligible universe. |
| Signal · selected sizing | Selected by the signal | Apply the same sizing callback to the active assets. |
| Cash | No assets | Earn 0% interest. |
| Buy and hold | First eligible cohort | Submit equal-weight purchases once. Retain fills and allow weights to drift. |

Every arm starts with the same cash. The first decision requires at least one instrument with `max(slow, vol_lookback + 1)` historical closes and falls on or after the optional ISO `start` date. Older bars supply warm-up history. New listings become eligible after their own warm-up. The four matched portfolios decide every `rebalance_sessions` union-calendar closes thereafter. An instrument on holiday retains its last observed history. Orders wait for its eligible open. Upload prices on a consistent adjustment basis.

The default signal uses the workbench's existing 20/60-session moving-average crossover. Inverse-volatility sizing uses the sample standard deviation of the most recent 20 daily log returns, floors that estimate at 0.001 per session, and normalizes the reciprocal volatilities of active assets. A per-instrument weight cap applies **after** normalization. Excess allocation stays in cash. The default weight cap is 100%.

The daily engine also accepts `Rebalance(weights)` from a portfolio strategy. Import `Rebalance` from `workbench.portfolio`. Rebalancing resubmits unchanged weights on the requested close, including zero targets for residual holdings. An identical pending order keeps its place. A changed target supersedes it under the existing execution policy. Returning an ordinary weight dictionary continues to submit target changes only.

## Custom signal and sizing

Edit the dashboard's Python editor, or pass a file with both callbacks. This example selects assets above their recent mean and assigns each active asset at most 25% of the book. The workbench supplies NumPy as `np` in compiled strategy source.

```python
def select_assets(history, params, *, account):
    return [symbol for symbol, h in history.items()
            if h.close[-1] > np.mean(h.close[-params["slow"]:])]


def size_positions(history, active, params, *, account):
    weight = min(0.25, 1.0 / len(active))
    return {symbol: weight for symbol in active}
```

The signal receives eligible history only. It returns an iterable of eligible symbol names. The sizing callback receives the active symbols in sorted order and returns absolute, nonnegative portfolio weights with total weight at most one. An empty selection targets cash. Each arm sees its own account, so later decisions can respond to edited positions and cash. Put custom inputs under `parameters` in the plan and read them through `params["parameters"]`.

An uploaded portfolio's original strategy is shown separately using its archived results in the common reporting window. It can carry positions and a different starting equity into that window. To measure its signal and sizing contributions, supply its explicit callbacks. The research tool does not infer a sizing formula for assets a strategy never selected.

## Read the result

Let **P** be the scheduled passive equal-weight P&L, **S** the signal/equal P&L, **W** the passive/selected-sizing P&L, and **F** the full P&L. All four figures include booked fees and slippage.

| Effect | Net P&L difference |
|---|---|
| Signal at equal weight | S − P |
| Sizing under passive exposure | W − P |
| Interaction | F − S − W + P |
| Combined advantage | F − P |

The interaction captures how the sizing effect changes when the signal selects the assets. The report shows average closing invested exposure, gross traded notional divided by mean equity (two-sided turnover), drawdown, costs, fills, and the first differing order event for each comparison. The export includes the plan, editable component source, data fingerprint, equity paths, forecast rows and six standalone portfolio ZIPs. Extract any inner ZIP and run `python -m workbench portfolio-replay runs/full.zip` or open two runs in the portfolio debugger.

A hand-check starts with 100 and buys five shares each of A and B at 10. A doubles to 20 while B stays at 10. At the next open those prices persist. The rebalanced account moves to 75 in each asset. The buy-and-hold account retains 100 in A and 50 in B. When A closes at 10 again, rebalanced equity is 112.50 and buy-and-hold equity is 100, before costs.

## Variance forecasts

For horizon `h`, the target is the sum of the next `h` squared close-to-close log returns on each instrument's own calendar. Persistence forecasts `h` times the trailing mean squared return. EWMA starts at the same trailing mean, updates on every subsequent observed squared return with decay `ewma_decay` (default 0.94), and forecasts `h` times the updated daily variance. Forecast units are cumulative variance over the requested horizon.

Bias (forecast minus outcome), MAE, RMSE and mean QLIKE use identical matured symbol-date pairs. QLIKE here is `log(forecast) + realized / forecast`, with a variance floor of 1e-12 for the loss calculation only. A lower value is better on the same observations. The report counts floored forecasts. Overlapping horizons share returns. Immature rows retain their forecasts and blank outcomes. These models produce forecasts independently of the six trading policies.

## Single-instrument experiments

Under **Single instrument → Overview**, enable the executable controls, or run:

```sh
python -m workbench single-baselines saved-single.zip --out controls.csv
```

Cash and buy-and-hold use the original single-instrument engine, timing, participation cap, cash rules and costs. The report measures full and holdout results with positions carried into the holdout. The existing chart also shows its frictionless first-open reference.
