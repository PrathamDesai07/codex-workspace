"""Command-line entry points for research diagnostics."""

import json
from pathlib import Path

import pandas as pd

from workbench.portfolio.bundles import load_portfolio
from workbench.portfolio.conformance import CASES, run_case, run_venue_case
from workbench.portfolio.debugger import compare_portfolios
from workbench.portfolio.decision import decision_replay
from workbench.portfolio.engine import DecisionEdit
from workbench.portfolio.paper import reconcile
from workbench.portfolio.paper_pnl import paper_pnl_bridge
from workbench.portfolio.research import capacity_sweep, forecast_outcomes, forecast_summary
from workbench.portfolio.venue import venue_report
from workbench.cli.common import iso_date, read_object
from workbench.research import registry
from workbench.research.observations import as_of


def commands(sub, write):
    def json_output(data):
        return json.dumps(data, indent=2, allow_nan=False).encode()

    def table_output(args, table, **summary):
        write(args.out, table.to_csv(index=False).encode())
        print(json.dumps({"out": str(args.out), "rows": len(table), **summary}))
        return 0

    def debug(args):
        result = compare_portfolios(load_portfolio(args.baseline), load_portfolio(args.candidate))
        write(args.out, json_output(result))
        print(json.dumps({"first_difference": result["first_difference"], "differences": len(result["differences"])}))
        return 0

    def cases(args):
        failures = {}
        for name in json.loads((CASES / "cases.json").read_text()):
            mismatch, bundle = run_case(name)
            if mismatch:
                failures[name] = mismatch
            if args.bundles:
                args.bundles.mkdir(exist_ok=True, parents=True)
                write(args.bundles / (name + ".zip"), bundle)
        venue_errors = run_venue_case()
        if venue_errors:
            failures["tokyo_new_york"] = venue_errors
        print(json.dumps({"passed": not failures, "failures": failures}, indent=2))
        return int(bool(failures))

    def edited(args):
        edit = DecisionEdit(pd.Timestamp(args.date), args.symbol, args.action, args.target, args.extra_sessions)
        report = decision_replay(load_portfolio(args.bundle), edit)
        write(args.out, json_output(report))
        print(json.dumps({key: report[key] for key in ("currency", "baseline_net_pnl", "edited_net_pnl", "decision_value")}))
        return 0

    def venues(args):
        report = venue_report(read_object(args.plan))
        write(args.out, json_output(report))
        print(json.dumps({"ending_equity": report["accounts"][-1]["equity"], "base_currency": report["base_currency"]}))
        return 0

    def bridge(args):
        paper = pd.read_csv(args.csv, dtype=str, keep_default_na=False)
        report = paper_pnl_bridge(load_portfolio(args.bundle), paper, args.paper_equity)
        write(args.out, json_output(report))
        print(json.dumps(report["components"]))
        return 0

    def forecast(args):
        rows = forecast_outcomes(load_portfolio(args.bundle), args.horizon, args.cutoffs)
        buckets = json.loads(forecast_summary(rows, args.calibration_target).to_json(orient="records"))
        return table_output(args, rows, buckets=buckets)

    def sweep(args):
        result = capacity_sweep(load_portfolio(args.bundle), json.loads(args.grid.read_text()))
        return table_output(args, result)

    def observations(args):
        data = pd.read_csv(args.csv, dtype=str, keep_default_na=False)
        return table_output(args, as_of(data, args.at))

    def paper(args):
        data = pd.read_csv(args.csv, dtype=str, keep_default_na=False)
        return table_output(args, reconcile(load_portfolio(args.bundle).result, data))

    def register(args):
        registry.initialize(args.registry, json.loads(args.plan.read_text()))
        print(json.dumps({"registry": str(args.registry)}))
        return 0

    def study_log(args):
        print(json_output(registry.history(args.registry)).decode())
        return 0

    def command(name, handler, description, *, output=True):
        parser = sub.add_parser(name, help=description)
        parser.set_defaults(handler=handler)
        if output:
            parser.add_argument("--out", type=Path, required=True, help="New report file.")
        return parser

    cmd = command("portfolio-debug", debug, "Trace differences between saved daily portfolio ZIPs.")
    cmd.add_argument("baseline", type=Path)
    cmd.add_argument("candidate", type=Path)
    cmd = command("conformance", cases, "Run the published portfolio accounting cases.", output=False)
    cmd.add_argument("--bundles", type=Path, help="Write the case bundles to a directory.")
    cmd = command("decision-replay", edited, "Edit one submitted target and rerun the trusted portfolio strategy.")
    cmd.add_argument("bundle", type=Path)
    cmd.add_argument("--date", type=iso_date, required=True)
    cmd.add_argument("--symbol", required=True)
    cmd.add_argument("--action", choices=("skip", "delay", "resize"), default="skip")
    cmd.add_argument("--target", type=float)
    cmd.add_argument("--extra-sessions", type=int, default=1)
    cmd = command("venue-replay", venues, "Replay timestamped quotes, FX, orders and settlement.")
    cmd.add_argument("plan", type=Path)
    cmd = command("paper-pnl", bridge, "Attribute paper minus simulated P&L at a common closing mark.")
    cmd.add_argument("bundle", type=Path)
    cmd.add_argument("csv", type=Path)
    cmd.add_argument("--paper-equity", type=float, help="Broker ending equity in the simulation account currency.")
    cmd = command("forecasts", forecast, "Match recorded portfolio forecasts to outcomes and booked P&L.")
    cmd.add_argument("bundle", type=Path)
    cmd.add_argument("--horizon", type=int, default=1)
    cmd.add_argument("--cutoffs", type=float, nargs="*", default=[])
    cmd.add_argument("--calibration-target", choices=("forward_return", "realized_variance"),
                     help="Use only when the recorded score predicts this target in the same units and horizon.")
    cmd = command("capacity", sweep, "Rerun a trusted portfolio strategy over an execution grid.")
    cmd.add_argument("bundle", type=Path)
    cmd.add_argument("--grid", type=Path, required=True)
    cmd = command("as-of", observations, "Inspect historical data revisions available at a decision instant.")
    cmd.add_argument("csv", type=Path)
    cmd.add_argument("--at", required=True)
    cmd = command("paper-reconcile", paper, "Match paper decisions and fills to a portfolio ZIP.")
    cmd.add_argument("bundle", type=Path)
    cmd.add_argument("csv", type=Path)
    cmd = command("study-init", register, "Register a plan in a new SQLite study database.", output=False)
    cmd.add_argument("registry", type=Path)
    cmd.add_argument("--plan", type=Path, required=True)
    cmd = command("study-log", study_log, "Read a registered study's trial and holdout history.", output=False)
    cmd.add_argument("registry", type=Path)
