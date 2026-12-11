"""Single-instrument setup, history, and analysis dashboard."""

from datetime import date
import json
import math
import traceback
import warnings

import pandas as pd
import streamlit as st

from workbench.data import Dataset, weekday_gaps
from workbench.engine import ENGINE_VERSION, Settings, performance
from workbench.experiment import DEFAULT_CAPITAL, DEFAULT_FEE_BPS, DEFAULT_HOLDOUT_SHARE, DEFAULT_SLIPPAGE_BPS, execute
from workbench.storage import Experiment, export, list_runs, load, save
from workbench.research.controls import single_controls
from workbench.strategy import STARTER_CODE, STARTER_PARAMETERS
from workbench.ui.charts import equity_chart, risk_chart
from workbench.ui.comparisons import compare_runs
from workbench.ui.shared import PLOT_CONFIG, example_data, format_metric, imported_data, metric_table
from workbench.ui.walk_forward import walk_forward_view
from workbench.ui.trades import show_trade_diagnostics, trade_inspector


def make_run(name: str, dataset: Dataset, bars: pd.DataFrame, code: str,
             params: dict, settings: Settings, *, selection: dict | None = None) -> Experiment:
    with warnings.catch_warnings(record=True) as caught:
        run = execute(name, dataset, bars, code, params, settings, selection=selection)
    if caught:
        with st.expander("Strategy warnings"):
            for warning in caught[:10]:
                st.text(str(warning.message))
    return run


def dataset_controls(*, walk_forward=False) -> tuple[Dataset | None, pd.DataFrame | None, Settings | None]:
    with st.sidebar:
        st.header("Backtest setup")
        upload = st.file_uploader("Daily bars", type=["csv"], help="CSV with date, symbol, open, high, low, close, volume.")
        try:
            dataset = example_data() if upload is None else imported_data(upload.getvalue(), upload.name)
        except (ValueError, UnicodeError) as error:
            st.error(f"CSV import failed. {error}")
            return None, None, None

        st.caption(dataset.source)
        symbol = st.selectbox("Symbol", sorted(dataset.bars["symbol"].unique()), key=f"symbol-{dataset.sha256}")
        available = dataset.bars.loc[dataset.bars["symbol"] == symbol].reset_index(drop=True)
        first = available["date"].iloc[0].date()
        last = available["date"].iloc[-1].date()
        selected_dates = st.date_input(
            "Date range", (first, last), min_value=first, max_value=last,
            key=f"dates-{dataset.sha256}-{symbol}",
        )
        if len(selected_dates) != 2:
            st.info("Select an end date.")
            return dataset, None, None
        start, end = selected_dates
        bars = available.loc[
            available["date"].between(pd.Timestamp(start), pd.Timestamp(end))
        ].reset_index(drop=True)
        if not 2 <= len(bars) <= 10_000:
            st.error("Select a date range with 2 to 10,000 daily bars.")
            return dataset, None, None

        holdout_bars = 0
        if walk_forward:
            st.caption(f"{len(bars):,} daily bars in the selected range")
        else:
            holdout = st.slider("Holdout share", 10, 50, DEFAULT_HOLDOUT_SHARE, step=5, format="%d%%")
            holdout_bars = min(len(bars) - 1, max(1, math.ceil(len(bars) * holdout / 100)))
            holdout_start = bars["date"].iloc[-holdout_bars].date()
            st.caption(f"{len(bars):,} bars · Holdout starts {holdout_start:%d %b %Y}")
        capital = st.number_input("Starting capital", min_value=1.0, value=DEFAULT_CAPITAL, step=1_000.0)
        fee_column, slip_column = st.columns(2)
        fee = fee_column.number_input("Fee (bps)", min_value=0.0, max_value=1_000.0, value=DEFAULT_FEE_BPS)
        slippage = slip_column.number_input("Slip (bps)", min_value=0.0, max_value=1_000.0, value=DEFAULT_SLIPPAGE_BPS)
        volume_percent = st.number_input(
            "Max fill (% of signal-day volume)", min_value=0.0, max_value=100.0, value=None,
            help="Leave blank for unrestricted fills. The cap uses the volume of the signal session.",
        )
        delay = st.number_input("Execution delay (sessions)", min_value=1, value=1, step=1,
                                help="One session is the next open after the signal close.")
        volume_share = None if volume_percent is None else volume_percent / 100
        gaps = weekday_gaps(bars)
        with st.expander("Data preview"):
            if len(gaps):
                example = ", ".join(gaps[:5].strftime("%Y-%m-%d"))
                st.caption(f"{len(gaps):,} weekdays without bars, including possible holidays. Examples: {example}.")
            st.dataframe(bars.tail(10), hide_index=True)
        return dataset, bars, Settings(capital, fee, slippage, holdout_bars, volume_share, delay)


def overview(run: Experiment) -> None:
    result, settings = run.result, run.settings
    full = performance(result, settings)
    names = ["Net return", "Benchmark return", "Max drawdown", "Sharpe ratio", "Trading costs", "Fills"]
    for column, name in zip(st.columns(len(names)), names):
        column.metric(name, format_metric(name, full[name]))

    chart_col, risk_col = st.columns([1.65, 1])
    with chart_col:
        st.subheader("Equity vs. benchmark")
        st.plotly_chart(equity_chart(run), theme=None, config=PLOT_CONFIG, key=f"equity-{run.id}")
    with risk_col:
        st.subheader("Drawdown & exposure")
        st.plotly_chart(risk_chart(run), theme=None, config=PLOT_CONFIG, key=f"risk-{run.id}")
    st.caption("Shading marks the chronological holdout. Benchmark is frictionless buy-and-hold from the first open.")

    if st.checkbox("Compare with executable cash and buy-and-hold controls", key=f"controls-{run.id}"):
        st.dataframe(single_controls(run).style.format({"net_return": "{:.2%}", "max_drawdown": "{:.2%}"}),
                     hide_index=True)
        st.caption("The controls share this run's capital, order delay, participation cap, fees and slippage. Holdout positions carry forward.")

    st.subheader("Performance by window")
    st.dataframe(metric_table({
        "Full run": full,
        "Development": performance(result, settings, stop=run.holdout_index),
        "Holdout": performance(result, settings, start=run.holdout_index),
    }))
    st.caption("The holdout carries positions forward. Annualized metrics assume 252 bars per year and a zero risk-free rate.")


def single_workbench() -> None:
    st.caption("Daily strategy research, backtesting, and trade analysis")
    workflow = st.sidebar.radio("Evaluation", ["Backtest", "Walk-forward"])
    dataset, bars, settings = dataset_controls(walk_forward=workflow == "Walk-forward")

    with st.expander("Strategy editor"):
        st.caption("Local Python · on_bar(history, params) returns a target from 0 to 1 and a dict of chart series.")
        name = st.text_input("Experiment name", "Moving-average crossover", max_chars=100)
        code_column, params_column = st.columns([2, 1])
        code = code_column.text_area("Python strategy", STARTER_CODE, height=300)
        params_text = params_column.text_area("Parameters (JSON)", json.dumps(STARTER_PARAMETERS, indent=2), height=210)
        params_column.caption("Signals are evaluated at the close. Target changes execute at the configured session's open.")

    if workflow == "Walk-forward":
        if settings is not None:
            walk_forward_view(dataset, bars, settings, name, code, params_text)
        return

    saved_runs = list_runs()
    if "preview" not in st.session_state:
        demo = example_data()
        st.session_state.preview = make_run(
            "Moving-average crossover", demo, demo.bars, STARTER_CODE, STARTER_PARAMETERS,
            Settings(DEFAULT_CAPITAL, DEFAULT_FEE_BPS, DEFAULT_SLIPPAGE_BPS,
                     math.ceil(len(demo.bars) * DEFAULT_HOLDOUT_SHARE / 100)),
        )

    button, history, _ = st.columns([1, 2, 1], vertical_alignment="bottom")
    if button.button("Run & save backtest", type="primary", disabled=settings is None, width="stretch"):
        try:
            params = json.loads(params_text)
            json.dumps(params, allow_nan=False)
            if not isinstance(params, dict):
                raise ValueError("Parameters must be a JSON object.")
            with st.spinner("Running backtest…"):
                current = make_run(name.strip() or "Untitled strategy", dataset, bars, code, params, settings)
                save(current)
            st.session_state.pending_run = current.id
            st.rerun()
        except (Exception, SystemExit) as error:
            st.error(f"Backtest failed. {error}")
            with st.expander("Error details"):
                st.code(traceback.format_exc())

    options = {"": "Sample preview", **saved_runs}
    if "pending_run" in st.session_state:
        st.session_state.run_history = st.session_state.pop("pending_run")
    run_id = history.selectbox("Experiment history", options, format_func=options.__getitem__, key="run_history")
    active = load(run_id) if run_id else st.session_state.preview
    st.subheader(active.name)
    date_start: date = active.bars["date"].iloc[0].date()
    date_end: date = active.bars["date"].iloc[-1].date()
    st.caption(f"{active.symbol} · {date_start:%d %b %Y} – {date_end:%d %b %Y} · "
               f"{active.source} · {'Saved experiment' if run_id else 'Synthetic preview'}")

    if run_id:
        download, rerun, _ = st.columns([1, 1, 3])
        download.download_button("Export experiment", lambda: export(active), file_name=f"backtest-{active.id[:8]}.zip",
                                 mime="application/zip", on_click="ignore")
        if rerun.button("Rerun snapshot", help=f"Run the saved code and bars with engine {ENGINE_VERSION}."):
            try:
                with st.spinner("Rerunning saved experiment…"):
                    snapshot = Dataset(active.bars, active.source, active.data_hash)
                    repeated = make_run(active.name, snapshot, active.bars, active.code, active.params,
                                        active.settings, selection=active.selection)
                    save(repeated)
                st.session_state.pending_run = repeated.id
                st.rerun()
            except (Exception, SystemExit) as error:
                st.error(f"Rerun failed. {error}")

    summary_tab, trades_tab, diagnostics_tab, comparison_tab = st.tabs(
        ["Overview", "Chart & trades", "Trade Diagnostics", "Compare runs"], key="results_tab", on_change="rerun",
    )
    if summary_tab.open:
        with summary_tab:
            overview(active)
    if trades_tab.open:
        with trades_tab:
            trade_inspector(active)
    if diagnostics_tab.open:
        with diagnostics_tab:
            show_trade_diagnostics(active)
    if comparison_tab.open:
        with comparison_tab:
            compare_runs(saved_runs)
