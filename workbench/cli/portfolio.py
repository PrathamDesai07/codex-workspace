"""Commands for shared-cash portfolio simulation and replay."""

import argparse
import json
from pathlib import Path

import pandas as pd

from workbench.cli.common import iso_date, read_object, write_output
from workbench.data import read_csv
from workbench.experiment import DEFAULT_CAPITAL, DEFAULT_FEE_BPS, DEFAULT_SLIPPAGE_BPS
from workbench.portfolio.bundles import export_portfolio, replay_portfolio
from workbench.portfolio.engine import EQUAL_WEIGHT, PortfolioSettings, run_portfolio


def portfolio_command(args: argparse.Namespace) -> int:
    bars = read_csv(args.csv.read_bytes(), args.csv.name, float_precision="round_trip").bars
    dates = bars["date"]
    first = pd.Timestamp(args.start) if args.start else dates.iloc[0]
    last = pd.Timestamp(args.end) if args.end else dates.iloc[-1]
    bars = bars.loc[dates.between(first, last)].reset_index(drop=True)
    code = EQUAL_WEIGHT if args.strategy is None else args.strategy.read_text(encoding="utf-8")
    params = {} if args.params is None else read_object(args.params)
    settings = PortfolioSettings(args.capital, args.currency, args.fee_bps, args.slippage_bps,
                                 args.max_volume_share, args.execution_delay_sessions)
    result = run_portfolio(bars, code, params, settings)
    write_output(args.out, export_portfolio(bars, code, params, settings, result))
    print(json.dumps({
        "bundle": str(args.out), "account_currency": settings.currency, "symbols": sorted(bars["symbol"].unique()),
        "sessions": len(result.equity), "end_equity": result.equity["equity"].iloc[-1],
        "net_return": result.equity["equity"].iloc[-1] / settings.capital - 1,
        "max_drawdown": result.equity["drawdown"].min(), "fills": len(result.fills),
    }, indent=2, allow_nan=False))
    return 0


def portfolio_replay_command(args: argparse.Namespace) -> int:
    differences = replay_portfolio(args.bundle)
    print(json.dumps({"matches": not differences, "different_files": differences}, indent=2))
    return int(bool(differences))


def register(commands) -> None:
    portfolio_parser = commands.add_parser("portfolio", help="Run a daily portfolio with one shared account.")
    portfolio_parser.add_argument("--csv", type=Path, required=True,
                                  help="Daily bars for all instruments, priced in the account currency.")
    portfolio_parser.add_argument("--currency", required=True, help="Account currency, such as USD or EUR.")
    portfolio_parser.add_argument("--start", type=iso_date)
    portfolio_parser.add_argument("--end", type=iso_date)
    portfolio_parser.add_argument("--strategy", type=Path, help="Trusted Python file defining on_session.")
    portfolio_parser.add_argument("--params", type=Path, help="JSON object with strategy parameters.")
    portfolio_parser.add_argument("--capital", type=float, default=DEFAULT_CAPITAL)
    portfolio_parser.add_argument("--fee-bps", type=float, default=DEFAULT_FEE_BPS)
    portfolio_parser.add_argument("--slippage-bps", type=float, default=DEFAULT_SLIPPAGE_BPS)
    portfolio_parser.add_argument("--max-volume-share", type=float,
                                  help="Cap fills using the fraction of volume known when the target was issued.")
    portfolio_parser.add_argument("--out", type=Path, required=True, help="New portfolio ZIP to create.")
    portfolio_parser.add_argument("--execution-delay-sessions", type=int, default=1)
    portfolio_parser.set_defaults(handler=portfolio_command)

    portfolio_replay_parser = commands.add_parser("portfolio-replay", help="Replay a trusted portfolio ZIP.")
    portfolio_replay_parser.add_argument("bundle", type=Path)
    portfolio_replay_parser.set_defaults(handler=portfolio_replay_command)
