# Multi-instrument portfolios

In the dashboard choose **Backtest mode → Portfolio** and upload a daily bars CSV. From the CLI:

```sh
python -m workbench portfolio --csv instruments.csv --currency USD --out portfolio.zip
python -m workbench portfolio-replay portfolio.zip
```

Use the [daily bars schema](single-instrument.md#daily-bars) and give each instrument a unique identifier, such as `XNYS:SPY` or `XTKS:1306`. The engine accepts distinct calendars by using the union of supplied session dates. Use an account currency for the entire input. Convert instruments into that currency before import, with point-in-time conversion rates appropriate for each bar field. The currency setting labels the account and export.

The default strategy targets equal weights across observed instruments when the set changes. Pass `--strategy strategy.py` to supply your own allocation rule and `--params params.json` for its parameters:

```python
def on_session(history, params):
    target = params["weights"]
    return {symbol: target[symbol] for symbol in history if symbol in target}
```

`history` maps each instrument that has started trading to read-only OHLCV arrays through its latest available close. Return nonnegative weights that sum to at most 1. Omitted instruments target zero. Unchanged weights drift with the market. By default, a target change is eligible at that instrument's next available open. The portfolio CLI supports longer delays with `--execution-delay-sessions`. A newer target replaces a pending one before that open.

The daily model values the portfolio at available opens and uses the latest close for instruments without a bar on that date. It sizes the orders from that common valuation, books sells before buys, and scales eligible buys proportionally if cash is limited. Fees and adverse slippage apply per fill. `--max-volume-share` caps each fill using the last volume observed for that instrument when its target was issued. Any remaining quantity expires after the attempt. Positions carry their last close between bars, with the price date recorded as `marked_on`.

Portfolio bundles record the strategy, settings, parameters, bars, equity, order attempts, fills, and position marks. Replay checks the file hashes and recomputes the tables from the embedded inputs. Use deterministic strategies and a compatible runtime for byte-for-byte replay. The portfolio model uses date-level execution batches, cash settlement at the modeled open, and fractional units. Intraday venue ordering, FX conversion, margin, short positions, and derivatives require additional execution models.

See [portfolio research tools](portfolio-research.md) to inspect signals, executions, and portfolio capacity.

Use [Compare against baselines](baselines.md) to run a signal and sizing rule through four matched portfolios plus cash and buy-and-hold controls.

For fixed-quantity orders with explicit quotes, timestamps, FX and settlement, use the [venue replay](venue-replay.md). The daily strategy runner accepts target weights. The timestamped runner accepts an order tape.
