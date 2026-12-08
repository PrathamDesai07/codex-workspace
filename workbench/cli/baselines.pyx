"""Compare executable daily models using a portfolio export or validated OHLCV data."""

import json
from pathlib import Path

from workbench.cli.common import read_object, write_output
from workbench.data import read_csv
from workbench.experiment import DEFAULT_CAPITAL, DEFAULT_FEE_BPS, DEFAULT_SLIPPAGE_BPS, load_bundle
from workbench.portfolio.baseline_models import DEFAULT_COMPONENTS, BaselinePlan
from workbench.portfolio.baselines import compare_baselines, demo_bars
from workbench.portfolio.bundles import load_portfolio
from workbench.portfolio.engine import PortfolioSettings
from workbench.research.controls import single_controls


def compare_command(args):
    saved = None
    if args.portfolio:
        if args.settings:
            raise ValueError("A portfolio ZIP supplies its own account and execution settings.")
        saved = load_portfolio(args.portfolio)
        bars, settings = saved.bars, saved.settings
    else:
        bars = read_csv(args.csv.read_bytes(), args.csv.name, float_precision="round_trip").bars if args.csv else demo_bars()
        defaults = dict(capital=DEFAULT_CAPITAL, currency="USD", fee_bps=DEFAULT_FEE_BPS, slippage_bps=DEFAULT_SLIPPAGE_BPS)
        settings = PortfolioSettings(**(defaults | (read_object(args.settings) if args.settings else {})))
    plan = BaselinePlan(**read_object(args.plan)) if args.plan else BaselinePlan()
    components = args.components.read_text(encoding="utf-8") if args.components else DEFAULT_COMPONENTS
    report = compare_baselines(bars, settings, plan, components, saved=saved)
    write_output(args.out, report.export())
    print(json.dumps({"out": str(args.out), "currency": settings.currency,
                      "first_decision": report.summary["first_decision"], "pnl_effects": report.summary["pnl_effects"]}))
    return 0


def controls_command(args):
    table = single_controls(load_bundle(args.bundle))
    write_output(args.out, table.to_csv(index=False).encode())
    print(json.dumps({"out": str(args.out), "rows": len(table)}))
    return 0


def register(commands):
    single = commands.add_parser("single-baselines", help="Compare a saved single-instrument run with executable controls.")
    single.add_argument("bundle", type=Path)
    single.add_argument("--out", type=Path, required=True, help="New full and holdout metrics CSV.")
    single.set_defaults(handler=controls_command)
    cmd = commands.add_parser("baselines", help="Compare matched signal and sizing policies and variance forecasts.")
    source = cmd.add_mutually_exclusive_group(required=True)
    source.add_argument("--csv", type=Path, help="Daily OHLCV in one account currency.")
    source.add_argument("--portfolio", type=Path, help="Saved portfolio ZIP with original costs and data.")
    source.add_argument("--demo", action="store_true", help="Use three synthetic instruments.")
    cmd.add_argument("--plan", type=Path, help="Baseline plan JSON.")
    cmd.add_argument("--settings", type=Path, help="Portfolio settings JSON for CSV or demo data.")
    cmd.add_argument("--components", type=Path, help="Trusted Python defining select_assets and size_positions.")
    cmd.add_argument("--out", type=Path, required=True, help="New report ZIP, including six replayable portfolios.")
    cmd.set_defaults(handler=compare_command)
