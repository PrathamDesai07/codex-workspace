"""Command-line dispatcher for Quant Workbench."""

import argparse
import sqlite3
from zipfile import BadZipFile

from workbench.cli import baselines, experiments, portfolio, research
from workbench.cli.common import write_output


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m workbench",
                                     description="Run and replay local Quant Workbench experiments.")
    commands = parser.add_subparsers(dest="command", required=True)
    experiments.register(commands)
    portfolio.register(commands)
    baselines.register(commands)
    research.commands(commands, write_output)
    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError, IndexError, BadZipFile, SyntaxError, SystemExit) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")
