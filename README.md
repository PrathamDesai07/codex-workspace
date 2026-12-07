# Quant Workbench

Quant Workbench is a local Python workbench for daily-bar backtesting and timestamped order replay. Test a strategy against a chronological holdout, simulate a portfolio with shared cash, or follow an order across venue quotes, FX conversion and cash settlement.

## Quick start

From the repository root, launch the Streamlit dashboard using Python 3.12 and uv.

```sh
uv run --no-project --python 3.12 --with-requirements requirements.txt streamlit run app.py
```

Alternatively, create an environment with `python -m venv .venv` using Python 3.12. Activate it with `.\.venv\Scripts\Activate.ps1` in PowerShell or `source .venv/bin/activate` on macOS and Linux.

```sh
python -m pip install -r requirements.txt
python -m streamlit run app.py
```

Open [localhost:8501](http://localhost:8501). **Single instrument** starts with synthetic bars. **Research tools → Backtest debugger** opens a worked example of how a volume cap changes a fill and the cash available at the next rebalance. The dashboard runs trusted strategy code with your local account's permissions.

For a headless run in the same environment, use the CLI.

```sh
python -m workbench run --out demo.zip
python -m workbench replay demo.zip
python -m workbench --help
```

## Guides

| To do this | Start here |
|---|---|
| Import daily bars, write a strategy, or inspect trades | [Single-instrument backtests](docs/single-instrument.md) |
| Simulate several instruments against one cash balance | [Multi-instrument portfolios](docs/portfolios.md) |
| Compare a signal and sizing rule with executable benchmarks | [Compare against baselines](docs/baselines.md) |
| Replay an experiment, select on validation, or stress execution assumptions | [Experiment workflows](docs/experiments.md) |
| Debug a portfolio, examine forecasts, reconcile paper fills, or register a study | [Portfolio research tools](docs/portfolio-research.md) |
| Change one decision and measure its effect on the book | [Decision replay](docs/portfolio-research.md#replay-one-decision) |
| Replay Tokyo and New York orders with native cash, settlement, and FX shocks | [Timestamped venue replay](docs/venue-replay.md) |

## Repository layout

| Path | Contents |
|---|---|
| [workbench/](workbench/) | Daily simulation, bar imports, strategy callbacks, experiment bundles, persistence, and compatibility imports |
| [workbench/portfolio/](workbench/portfolio/) | Shared-cash execution, portfolio bundles, debugging, capacity, and paper reconciliation |
| [workbench/research/](workbench/research/) | Parameter selection, study registry, matched comparisons, scenarios, and observations |
| [workbench/ui/](workbench/ui/) | Streamlit views and chart builders used by [app.py](app.py) |
| [workbench/cli/](workbench/cli/) | Command registration and handlers for `python -m workbench` |
| [examples/](examples/) | Ready-to-run parameter grids, execution grids, and a study plan |
| [conformance/](conformance/) | Portable market data, target schedules, and expected ledgers |
| [tests/](tests/) | Engine, portfolio, and research regression suites |

## Verification

```sh
python -m unittest discover -s tests -v
python -m workbench conformance
```

Saved dashboard experiments live in `.workbench/history.sqlite3`. CLI commands write exports to the paths you specify.
