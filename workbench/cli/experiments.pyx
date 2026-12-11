"""Commands for daily backtests, selection, replay, and matched comparisons."""

import argparse
from dataclasses import asdict
from functools import partial
from hashlib import sha256
import json
from math import ceil
from pathlib import Path

import pandas as pd

from workbench.cli.common import iso_date, read_object, write_output
from workbench.data import Dataset, read_csv, sample_data
from workbench.engine import Settings, performance
from workbench.experiment import (
    DEFAULT_CAPITAL, DEFAULT_FEE_BPS, DEFAULT_HOLDOUT_SHARE, DEFAULT_SLIPPAGE_BPS, execute, load_bundle, replay,
)
from workbench.research import registry
from workbench.research.comparison import ComparisonSettings, compare, export_comparison
from workbench.research.scenarios import export_scenarios, run_scenarios
from workbench.research.study import bars_fingerprint, evaluate_selection, metric_values, select_parameters
from workbench.research.walk_forward import WalkForwardPlan, export_walk_forward, run_walk_forward
from workbench.storage import export
from workbench.strategy import STARTER_CODE, STARTER_PARAMETERS


def bars_for(path: Path | None, symbol: str | None, start: str | None,
             end: str | None) -> tuple[Dataset, pd.DataFrame]:
    dataset = sample_data() if path is None else read_csv(path.read_bytes(), path.name)
    available = dataset.bars
    symbols = available["symbol"].unique()
    if symbol is None:
        if len(symbols) != 1:
            raise ValueError("Choose --symbol when the CSV contains multiple symbols.")
        symbol = str(symbols[0])
    bars = available.loc[available["symbol"] == symbol]
    if bars.empty:
        raise ValueError(f"No bars are available for {symbol}.")
    first = pd.Timestamp(start) if start is not None else bars["date"].iloc[0]
    last = pd.Timestamp(end) if end is not None else bars["date"].iloc[-1]
    selected = bars.loc[bars["date"].between(first, last)].reset_index(drop=True)
    if len(selected) < 2:
        raise ValueError("Select a date range with at least two daily bars.")
    return dataset, selected


def strategy_for(args: argparse.Namespace) -> tuple[str, dict]:
    if args.strategy is None:
        code, defaults = STARTER_CODE, STARTER_PARAMETERS
    else:
        code, defaults = args.strategy.read_text(encoding="utf-8"), {}
    return code, read_object(args.params) if args.params is not None else defaults


def run_command(args: argparse.Namespace) -> int:
    dataset, bars = bars_for(args.csv, args.symbol, args.start, args.end)
    code, params = strategy_for(args)
    if not 0 < args.holdout_share < 100:
        raise ValueError("Holdout share must be greater than 0 and less than 100.")
    holdout = min(len(bars) - 1, ceil(len(bars) * args.holdout_share / 100))
    settings = Settings(args.capital, args.fee_bps, args.slippage_bps, holdout, args.max_volume_share,
                        args.execution_delay_sessions)
    run = execute(args.name, dataset, bars, code, params, settings)
    write_output(args.out, export(run))
    print(json.dumps({
        "bundle": str(args.out),
        "full": metric_values(performance(run.result, settings)),
        "development": metric_values(performance(run.result, settings, stop=run.holdout_index)),
        "holdout": metric_values(performance(run.result, settings, start=run.holdout_index)),
    }, indent=2, allow_nan=False))
    return 0


def select_command(args: argparse.Namespace) -> int:
    _, bars = bars_for(args.csv, args.symbol, args.start, args.end)
    code, params = strategy_for(args)
    settings = Settings(args.capital, args.fee_bps, args.slippage_bps, holdout_bars=0,
                        max_volume_share=args.max_volume_share,
                        execution_delay_sessions=args.execution_delay_sessions)
    grid = read_object(args.grid)
    record_trial = None
    if args.registry:
        sweep = registry.start_sweep(args.registry, args.train_end, args.validation_end, {
            "grid": grid, "parameters": params, "strategy_sha256": sha256(code.encode()).hexdigest(),
            "bars_sha256": bars_fingerprint(bars), "settings": asdict(settings),
        })
        record_trial = partial(registry.record_trial, args.registry, sweep)
    selection = select_parameters(args.name, bars, code, params, grid, settings,
                                  args.train_end, args.validation_end, record_trial=record_trial)
    write_output(args.out, json.dumps(selection, indent=2, allow_nan=False).encode("utf-8"))
    if args.registry:
        registry.freeze(args.registry, sweep, selection["sha256"])
    print(json.dumps({
        "selection": str(args.out),
        "selected_trial": selection["selected_trial"],
        "trial_count": len(selection["trials"]),
        "winner": selection["trials"][selection["selected_trial"] - 1],
    }, indent=2, allow_nan=False))
    return 0


def walk_forward_command(args: argparse.Namespace) -> int:
    _, bars = bars_for(args.csv, args.symbol, args.start, args.end)
    code, params = strategy_for(args)
    settings = Settings(args.capital, args.fee_bps, args.slippage_bps, 0, args.max_volume_share,
                        args.execution_delay_sessions)
    plan = WalkForwardPlan(args.train_sessions, args.validation_sessions, args.test_sessions,
                           args.mode, args.gap_sessions)
    report = run_walk_forward(args.name, bars, code, params, read_object(args.grid), settings, plan)
    write_output(args.out, export_walk_forward(report))
    summary = {key: report.manifest[key] for key in ("fold_count", "test_sessions", "first_test", "last_test", "summary")}
    print(json.dumps({"bundle": str(args.out), **summary}, indent=2, allow_nan=False))
    return 0


def evaluate_command(args: argparse.Namespace) -> int:
    selection = read_object(args.selection)
    market = selection["dataset"]
    dataset, bars = bars_for(args.csv, market["symbol"], market["start"], market["end"])
    on_test_start = partial(registry.open_holdout, args.registry) if args.registry else None
    run = evaluate_selection(selection, dataset, bars, on_test_start=on_test_start)
    if args.registry:
        registry.append(args.registry, "test_result", {"sha256": selection["sha256"],
                        "test": metric_values(performance(run.result, run.settings, start=run.holdout_index))})
    write_output(args.out, export(run))
    print(json.dumps({
        "bundle": str(args.out),
        "selected_trial": selection["selected_trial"],
        "test_start": selection["windows"]["test_start"],
        "test": metric_values(performance(run.result, run.settings, start=run.holdout_index)),
    }, indent=2, allow_nan=False))
    return 0


def replay_command(args: argparse.Namespace) -> int:
    _, differences = replay(args.bundle)
    print(json.dumps({"matches": not differences, "different_files": differences}, indent=2))
    return int(bool(differences))


def compare_command(args: argparse.Namespace) -> int:
    settings = ComparisonSettings(
        window=args.window, block_size=args.block_size, resamples=args.resamples, seed=args.seed,
        top_sessions=args.top_sessions, extra_fee_bps=args.extra_fee_bps,
    )
    report = compare(load_bundle(args.candidate), load_bundle(args.baseline), settings)
    write_output(args.out, export_comparison(report))
    print(json.dumps({"bundle": str(args.out), **report.summary}, indent=2, allow_nan=False))
    return 0


def scenarios_command(args: argparse.Namespace) -> int:
    report = run_scenarios(load_bundle(args.candidate), load_bundle(args.baseline),
                           read_object(args.grid), window=args.window)
    write_output(args.out, export_scenarios(report))
    print(json.dumps({"bundle": str(args.out), "scenarios": len(report.scenarios),
                      "window": report.manifest["window"]}, indent=2, allow_nan=False))
    return 0


def add_run_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--csv", type=Path, help="Daily bars CSV. Defaults to synthetic data.")
    parser.add_argument("--symbol", help="Symbol to select from the CSV.")
    parser.add_argument("--start", type=iso_date, help="First session date, inclusive.")
    parser.add_argument("--end", type=iso_date, help="Last session date, inclusive.")
    parser.add_argument("--strategy", type=Path, help="Trusted Python file defining on_bar.")
    parser.add_argument("--params", type=Path, help="JSON object with strategy parameters.")
    parser.add_argument("--name", default="Daily strategy")
    parser.add_argument("--capital", type=float, default=DEFAULT_CAPITAL)
    parser.add_argument("--fee-bps", type=float, default=DEFAULT_FEE_BPS)
    parser.add_argument("--slippage-bps", type=float, default=DEFAULT_SLIPPAGE_BPS)
    parser.add_argument("--max-volume-share", type=float,
                        help="Cap each fill at this fraction (0 to 1) of the signal session's volume.")
    parser.add_argument("--execution-delay-sessions", type=int, default=1,
                        help="Execute target changes this many trading sessions after the signal close.")
    parser.add_argument("--out", type=Path, required=True, help="New output file to create.")


def register(commands) -> None:
    run_parser = commands.add_parser("run", help="Run a daily backtest and export a ZIP.")
    add_run_arguments(run_parser)
    run_parser.add_argument("--holdout-share", type=float, default=DEFAULT_HOLDOUT_SHARE)
    run_parser.set_defaults(handler=run_command)

    select_parser = commands.add_parser("select", help="Select on validation and save the chosen configuration.")
    add_run_arguments(select_parser)
    select_parser.add_argument("--grid", type=Path, required=True, help="JSON object mapping parameters to arrays.")
    select_parser.add_argument("--train-end", type=iso_date, required=True, help="Last training session, inclusive.")
    select_parser.add_argument("--validation-end", type=iso_date, required=True, help="Last validation session, inclusive.")
    select_parser.add_argument("--registry", type=Path, help="Record trials in an existing study database.")
    select_parser.set_defaults(handler=select_command)

    walk = commands.add_parser("walk-forward", help="Select on past validation windows and test successive periods.")
    add_run_arguments(walk)
    walk.add_argument("--grid", type=Path, required=True, help="JSON object mapping parameters to arrays.")
    walk.add_argument("--train-sessions", type=int, required=True, help="Initial training history in daily bars.")
    walk.add_argument("--validation-sessions", type=int, required=True, help="Sessions used to rank candidates.")
    walk.add_argument("--test-sessions", type=int, required=True, help="Sessions between successive selections.")
    walk.add_argument("--mode", choices=("rolling", "expanding"), default="rolling")
    walk.add_argument("--gap-sessions", type=int, default=0, help="Sessions between validation and test.")
    walk.set_defaults(handler=walk_forward_command)

    evaluate_parser = commands.add_parser("evaluate", help="Evaluate a saved selection on the test window.")
    evaluate_parser.add_argument("selection", type=Path)
    evaluate_parser.add_argument("--csv", type=Path, help="Same daily bars CSV used in selection.")
    evaluate_parser.add_argument("--out", type=Path, required=True, help="New backtest ZIP to create.")
    evaluate_parser.add_argument("--registry", type=Path, help="Record access to the registered holdout.")
    evaluate_parser.set_defaults(handler=evaluate_command)

    replay_parser = commands.add_parser("replay", help="Run a trusted ZIP again and compare its tables.")
    replay_parser.add_argument("bundle", type=Path)
    replay_parser.set_defaults(handler=replay_command)

    compare_parser = commands.add_parser("compare", help="Match two saved runs and export a paired report.")
    compare_parser.add_argument("candidate", type=Path, help="Candidate experiment ZIP.")
    compare_parser.add_argument("baseline", type=Path, help="Baseline experiment ZIP.")
    defaults = ComparisonSettings()
    compare_parser.add_argument("--window", choices=("holdout", "full"), default=defaults.window)
    compare_parser.add_argument("--block-size", type=int, default=defaults.block_size)
    compare_parser.add_argument("--resamples", type=int, default=defaults.resamples)
    compare_parser.add_argument("--seed", type=int, default=defaults.seed)
    compare_parser.add_argument("--top-sessions", type=int, default=defaults.top_sessions)
    compare_parser.add_argument("--extra-fee-bps", type=float, default=defaults.extra_fee_bps,
                                help="Rerun both trusted strategies with this additional fee per fill.")
    compare_parser.add_argument("--out", type=Path, required=True, help="New comparison ZIP to create.")
    compare_parser.set_defaults(handler=compare_command)

    scenario_parser = commands.add_parser("scenarios", help="Replay two saved runs under a shared execution grid.")
    scenario_parser.add_argument("candidate", type=Path, help="Trusted candidate experiment ZIP.")
    scenario_parser.add_argument("baseline", type=Path, help="Trusted baseline experiment ZIP.")
    scenario_parser.add_argument("--grid", type=Path, required=True, help="JSON execution grid.")
    scenario_parser.add_argument("--window", choices=("holdout", "full"), default=defaults.window)
    scenario_parser.add_argument("--out", type=Path, required=True, help="New scenario ZIP to create.")
    scenario_parser.set_defaults(handler=scenarios_command)
