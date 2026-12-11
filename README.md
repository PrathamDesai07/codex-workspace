# Quant Workbench

Quant Workbench is a local C++17 workbench with a Python strategy API for daily-bar backtesting and timestamped order replay. Test a strategy against a chronological holdout, simulate a portfolio with shared cash, or follow an order across venue quotes, FX conversion and cash settlement.

## Quick start

Install from the repository root with CPython 3.12 and a C++17 compiler. On Linux or macOS use GCC or Clang. On Windows use the Visual Studio C++ build tools. A Python development installation with the CPython headers is required when building from source.

```sh
python -m venv .venv
```

Activate the environment with `source .venv/bin/activate` on macOS/Linux or `.\.venv\Scripts\Activate.ps1` in PowerShell, then build and launch.

```sh
python -m pip install -e .
quant-workbench-ui
```

The existing `python -m streamlit run app.py` entry point also works from the checkout. An installed wheel provides both `quant-workbench` and `quant-workbench-ui` outside the checkout.

Open [localhost:8501](http://localhost:8501). **Single instrument** starts with synthetic bars. **Research tools → Backtest debugger** opens a worked example of how a volume cap changes a fill and the cash available at the next rebalance. The dashboard runs trusted strategy code with your local account's permissions.

For a headless run in the same environment, use the CLI.

```sh
python -m workbench run --out demo.zip
python -m workbench replay demo.zip
python -m workbench --help
```

## C++ implementation

The build compiles the checked-in C++ translation units for daily and portfolio accounting, timestamped replay, research, storage, CLI commands and Streamlit views. The order sizing, fill accounting, cost basis and variance forecast kernels are handwritten C++17 in [cpp/src](cpp/src), with headers in [cpp/include/workbench](cpp/include/workbench). Other application modules use [Cython integration sources](workbench/) and their [generated C++](cpp/generated/workbench/). Python supplies the public import paths, user strategy callbacks, launchers, and the pandas, NumPy, Plotly and Streamlit runtime. Existing Python strategies and experiment ZIPs use the same entry points.

After editing a `.pyx` or `.pxd` file, regenerate its C++ with the pinned translator from the root, then rebuild. A normal install builds from C++ directly.

```sh
python -m pip install Cython==3.1.4
python tools/generate_cpp.py
python -m pip install -e .
```

## Guides

| To do this | Start here |
|---|---|
| Import daily bars, write a strategy, or inspect trades | [Single-instrument backtests](docs/single-instrument.md) |
| Simulate several instruments against one cash balance | [Multi-instrument portfolios](docs/portfolios.md) |
| Compare a signal and sizing rule with executable benchmarks | [Compare against baselines](docs/baselines.md) |
| Run rolling or expanding walk-forward tests from the CLI or dashboard | [Walk-forward testing](docs/experiments.md#walk-forward-testing) |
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

Saved dashboard experiments live in `.workbench/history.sqlite3` under the checkout, or under the launch directory for an installed wheel. CLI commands write exports to the paths you specify.
