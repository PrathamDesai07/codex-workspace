"""Run the command-line workbench with python -m workbench."""

from workbench.cli import main
from workbench.cli.common import iso_date, read_object, write_output
from workbench.cli.experiments import (
    add_run_arguments, bars_for, compare_command, evaluate_command, replay_command, run_command,
    scenarios_command, select_command, strategy_for,
)
from workbench.cli.portfolio import portfolio_command, portfolio_replay_command

if __name__ == "__main__":
    raise SystemExit(main())
