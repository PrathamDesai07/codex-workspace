"""Streamlit entry point for the local Quant Workbench."""

from datetime import date
import json
import math
import traceback
import warnings

import pandas as pd
import streamlit as st

from workbench.charts import (
    episode_chart, equity_chart, excursion_chart, paired_return_chart, price_chart, risk_chart, scenario_heatmap,
)
from workbench.comparison import ComparisonSettings, compare, export_comparison
from workbench.data import Dataset, read_csv, sample_data, weekday_gaps
from workbench.diagnostics import export_trade_diagnostics, trade_diagnostics
from workbench.engine import ENGINE_VERSION, Settings, performance
from workbench.experiment import (
    DEFAULT_CAPITAL, DEFAULT_FEE_BPS, DEFAULT_HOLDOUT_SHARE, DEFAULT_SLIPPAGE_BPS,
    execute,
)
from workbench.portfolio import EQUAL_WEIGHT, PortfolioSettings, run_portfolio
from workbench.portfolio_bundle import export_portfolio
from workbench.research_ui import research_tools
from workbench.scenarios import MAX_SCENARIOS, export_scenarios, run_scenarios
from workbench.storage import Experiment, export, list_runs, load, save
from workbench.strategy import STARTER_CODE, STARTER_PARAMETERS

st.set_page_config(page_title="Quant Workbench", page_icon="📊", layout="wide")

PLOT_CONFIG = {"displaylogo": False, "scrollZoom": True}
COST_METRICS = {"Trading costs", "Net realized P&L"}


@st.cache_data
def example_data() -> Dataset:
    return sample_data()


@st.cache_data(max_entries=1)
def imported_data(contents: bytes, source: str, *, float_precision: str | None = None) -> Dataset:
    return read_csv(contents, source, float_precision=float_precision)


def make_run(name: str, dataset: Dataset, bars: pd.DataFrame, code: str,
             params: dict, settings: Settings, *, selection: dict | None = None) -> Experiment:
    with warnings.catch_warnings(record=True) as caught:
        run = execute(name, dataset, bars, code, params, settings, selection=selection)
    if caught:
        with st.expander("Strategy warnings"):
            for warning in caught[:10]:
                st.text(str(warning.message))
    return run


def format_metric(name: str, value: float) -> str:
    if not math.isfinite(value):
        return "—"
    if name == "Fills":
        return f"{value:,}"
    if name in COST_METRICS or name == "Sharpe ratio":
        return f"{value:,.2f}"
    return f"{value:.2%}"


def metric_table(windows: dict[str, dict]) -> pd.DataFrame:
    return pd.DataFrame({
        label: {name: format_metric(name, value) for name, value in metrics.items()}
        for label, metrics in windows.items()
    }).rename_axis("Metric")


def dataset_controls() -> tuple[Dataset | None, pd.DataFrame | None, Settings | None]:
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

    st.subheader("Performance by window")
    st.dataframe(metric_table({
        "Full run": full,
        "Development": performance(result, settings, stop=run.holdout_index),
        "Holdout": performance(result, settings, start=run.holdout_index),
    }))
    st.caption("The holdout carries positions forward. Annualized metrics assume 252 bars per year and a zero risk-free rate.")


def trade_inspector(run: Experiment) -> None:
    overlays = [column for column in run.result.signals if column not in {"date", "target"}]
    left, right = st.columns([2, 1])
    selected = left.multiselect("Price overlays", overlays, default=overlays[:2], key=f"overlays-{run.id}")
    panel = right.selectbox(
        "Lower panel", ["Volume", "None", "Target allocation", *[f"Series: {name}" for name in overlays]],
        key=f"panel-{run.id}",
    )
    chart = st.plotly_chart(
        price_chart(run, selected, panel), theme=None,
        selection_mode="points", on_select="rerun",
        config={**PLOT_CONFIG, "doubleClick": "reset"}, key=f"price-{run.id}",
    )
    raw_points = chart.selection.points
    chart_order = raw_points[-1].get("customdata") if raw_points else None

    st.subheader("Order log")
    orders = run.result.orders
    if orders.empty:
        st.info("This run did not generate any orders.")
        return
    order_statuses = ["Filled", "Partially filled", "Rejected", "Unfilled"]
    statuses = st.multiselect("Order status", order_statuses, default=order_statuses,
                              key=f"order-status-{run.id}")
    visible = orders.loc[orders["status"].isin(statuses)]
    st.dataframe(visible, hide_index=True, column_config={
        "id": "Order", "signal_date": "Signal date", "fill_date": "Fill date", "quantity": st.column_config.NumberColumn(format="%.5f"),
        "fill_price": st.column_config.NumberColumn(format="%.4f"),
        "realized_pnl": st.column_config.NumberColumn("Net realized P&L", format="%.2f"),
    })
    if visible.empty:
        return
    ids = visible["id"].tolist()
    chosen = st.selectbox(
        "Inspect order", ids, index=ids.index(chart_order) if chart_order in ids else 0,
        key=f"order-detail-{run.id}-{chart_order}", format_func=lambda order_id: f"Order #{order_id}",
    )
    order = visible.loc[visible["id"] == chosen].iloc[0]
    date_value = pd.Timestamp(order["signal_date"])
    if pd.notna(order["fill_date"]):
        st.write(f"{order['side']} at {pd.Timestamp(order['fill_date']):%d %b %Y} open · "
                 f"Fill {order['fill_price']:,.4f} · Fee {order['fee']:,.2f} · Slippage {order['slippage']:,.2f}")
    if isinstance(order["reason"], str) and order["reason"]:
        st.write(order["reason"])
    if run.result.ledger is not None:
        recorded = run.result.ledger.order_ledger
        detail = recorded.loc[recorded["id"] == chosen].iloc[0]
        if pd.notna(detail["requested_quantity"]):
            st.caption(f"Requested {detail['requested_quantity']:,.6g} shares · "
                       f"Unfilled {detail['remaining_quantity']:,.6g}")
        if order["status"] == "Rejected":
            st.caption(f"Attempted {pd.Timestamp(detail['execution_date']):%d %b %Y} open")
    signal = run.result.signals.loc[run.result.signals["date"] == date_value]
    st.caption(f"Triggering signal · {date_value:%d %b %Y} close")
    st.dataframe(signal.drop(columns="date"), hide_index=True)


def show_trade_diagnostics(run: Experiment) -> None:
    try:
        report = trade_diagnostics(run)
    except ValueError as error:
        st.info(str(error))
        return
    if report.episodes.empty:
        st.info("This run never opened a position.")
        return

    status_column, unit_column = st.columns(2)
    status = status_column.selectbox("Position status", ["All", "Closed", "Open"], key=f"episode-status-{run.id}")
    unit = unit_column.selectbox("Excursion units", ["Account currency", "Basis points of first entry"],
                                 key=f"episode-unit-{run.id}")
    normalized = unit != "Account currency"
    visible = report.episodes if status == "All" else report.episodes.loc[report.episodes["status"] == status]
    if visible.empty:
        st.info("No position episodes match this filter.")
        return

    chart = st.plotly_chart(excursion_chart(visible, normalized=normalized), theme=None, config=PLOT_CONFIG,
                            selection_mode="points", on_select="rerun", key=f"excursions-{run.id}-{status}-{unit}")
    st.caption("Select a point to inspect its fills and P&L path. Open episodes use their last close mark.")
    selected = chart.selection.points
    point_data = selected[-1].get("customdata") if selected else None
    point_id = point_data[0] if point_data else None
    ids = visible["episode_id"].tolist()
    suffix = "_bps" if normalized else ""
    columns = {
        "episode_id": "Episode", "status": "Status", "entry_date": "Entry", "exit_date": "Exit",
        "sessions": "Sessions", f"net_pnl{suffix}": "Net P&L", f"mae{suffix}": "MAE", f"mfe{suffix}": "MFE",
    }
    st.dataframe(visible[list(columns)].rename(columns=columns), hide_index=True, column_config={
        **{date: st.column_config.DateColumn(format="YYYY-MM-DD") for date in ("Entry", "Exit")},
        **{label: st.column_config.NumberColumn(format="%.2f") for label in ("Net P&L", "MAE", "MFE")},
    })
    st.download_button("Export filtered episodes", lambda: export_trade_diagnostics(run, report, ids),
                       file_name=f"trade-diagnostics-{run.id[:8]}.zip", mime="application/zip", on_click="ignore")

    episode_id = st.selectbox("Inspect episode", ids, index=ids.index(point_id) if point_id in ids else 0,
                              format_func=lambda value: f"Episode #{value}",
                              key=f"episode-details-{run.id}-{status}-{point_id}")
    path = report.path.loc[report.path["episode_id"] == episode_id]
    st.plotly_chart(episode_chart(run.bars, path, normalized=normalized), theme=None, config=PLOT_CONFIG,
                    key=f"episode-chart-{run.id}-{episode_id}")
    st.subheader("Episode fills")
    fills = report.fills.loc[report.fills["episode_id"] == episode_id].drop(columns="episode_id")
    st.dataframe(fills, hide_index=True, column_config={
        "id": "Fill", "order_id": "Order", "fill_date": st.column_config.DateColumn("Session", format="YYYY-MM-DD"),
        "fill_price": st.column_config.NumberColumn(format="%.4f"),
        "quantity": st.column_config.NumberColumn(format="%.5f"),
        "realized_pnl": st.column_config.NumberColumn("Net realized P&L", format="%.2f"),
    })


def show_scenarios(candidate: Experiment, baseline: Experiment, window: str) -> None:
    with st.expander("Matched execution scenarios"):
        st.caption(
            f"Replay both trusted strategies with each combination of assumptions, up to {MAX_SCENARIOS}. "
            "Use comma-separated values. Use null for an unlimited volume cap."
        )
        with st.form("scenario-grid"):
            left, right = st.columns(2)
            fee = candidate.settings.fee_bps
            fees = left.text_input("Fees (bps)", f"{fee}, {min(fee + 5, 1000)}" if fee < 1000 else str(fee))
            slippage = right.text_input("Slippage (bps)", str(candidate.settings.slippage_bps))
            caps = left.text_input("Volume caps (fractions)", "null, 0.1")
            delays = right.text_input("Execution delays (sessions)", "1, 2")
            submitted = st.form_submit_button("Run scenario grid")
        request = (candidate.id, baseline.id, window, fees, slippage, caps, delays)
        if submitted:
            st.session_state.pop("scenario_report", None)
            try:
                grid = {
                    "fee_bps": json.loads(f"[{fees}]"),
                    "slippage_bps": json.loads(f"[{slippage}]"),
                    "max_volume_share": json.loads(f"[{caps}]"),
                    "execution_delay_sessions": json.loads(f"[{delays}]"),
                }
                with st.spinner("Replaying matched scenarios…"):
                    st.session_state.scenario_report = (request, run_scenarios(candidate, baseline, grid, window=window))
            except ValueError as error:
                st.error(str(error))
        cached = st.session_state.get("scenario_report")
        if cached is None or cached[0] != request:
            return
        report = cached[1]
        saved_gap = report.manifest["saved_return_difference"] * 100
        st.caption(f"Saved comparison in this window · {saved_gap:+.2f} pp")
        grid = report.manifest["grid"]
        left, right = st.columns(2)
        slip = left.selectbox("Heatmap slippage (bps)", grid["slippage_bps"])
        delay = right.selectbox("Heatmap delay (sessions)", grid["execution_delay_sessions"])
        rows = report.scenarios
        shown = rows.loc[rows["slippage_bps"].eq(slip) & rows["execution_delay_sessions"].eq(delay)]
        st.plotly_chart(scenario_heatmap(shown), theme=None, config=PLOT_CONFIG)

        summary = shown[[
            "scenario_id", "fee_bps", "max_volume_share", "cumulative_return_difference",
            "candidate_net_pnl", "baseline_net_pnl", "candidate_max_drawdown", "baseline_max_drawdown",
            "candidate_filled_notional", "baseline_filled_notional",
            "candidate_quantity_fill_rate", "baseline_quantity_fill_rate",
        ]].copy()
        summary["cumulative_return_difference"] *= 100
        st.dataframe(summary, hide_index=True, column_config={
            "scenario_id": "Scenario",
            "fee_bps": "Fee (bps)",
            "max_volume_share": "Volume fraction",
            "cumulative_return_difference": st.column_config.NumberColumn("Return gap (pp)", format="%.2f"),
            **{f"{role}_{field}": st.column_config.NumberColumn(f"{role.title()} {label}", format=fmt)
               for role in ("candidate", "baseline")
               for field, label, fmt in (
                   ("net_pnl", "net P&L", "localized"), ("max_drawdown", "drawdown", "percent"),
                   ("filled_notional", "filled notional", "localized"),
                   ("quantity_fill_rate", "share fill rate", "percent"),
               )},
        })
        scenario_id = st.selectbox("Inspect scenario", shown["scenario_id"], format_func=lambda value: f"Scenario {value}")
        daily = report.daily.loc[report.daily["scenario_id"].eq(scenario_id)]
        st.plotly_chart(paired_return_chart(daily), theme=None, config=PLOT_CONFIG, key="scenario-return")
        role = st.selectbox("Inspect orders", options=["candidate", "baseline"], format_func=str.title)
        orders = report.orders.loc[report.orders["scenario_id"].eq(scenario_id) & report.orders["role"].eq(role)]
        if orders.empty:
            st.info("No orders in this scenario and window.")
        else:
            st.dataframe(orders.drop(columns=["scenario_id", "role"]), hide_index=True)
            order_id = st.selectbox("Order to inspect", orders["id"], format_func=lambda value: f"Order {value}")
            fills = report.fills.loc[
                report.fills["scenario_id"].eq(scenario_id) & report.fills["role"].eq(role)
                & report.fills["order_id"].eq(order_id)
            ]
            if fills.empty:
                st.caption("This order has no fill.")
            else:
                st.dataframe(fills.drop(columns=["scenario_id", "role"]), hide_index=True)
        st.download_button("Export scenario grid", lambda: export_scenarios(report),
                           file_name="matched-scenarios.zip", mime="application/zip", on_click="ignore")


def compare_runs(saved: dict[str, str]) -> None:
    if len(saved) < 2:
        st.info("Save two backtests to compare results.")
        return
    left, right = st.columns(2)
    ids = list(saved)
    left_id = left.selectbox("Candidate", ids, format_func=saved.__getitem__)
    right_id = right.selectbox("Baseline", ids, index=1, format_func=saved.__getitem__)
    if left_id == right_id:
        st.info("Choose two different runs.")
        return
    candidate, baseline = load(left_id), load(right_id)
    runs = {"Candidate": candidate, "Baseline": baseline}
    with st.expander("Run assumptions"):
        st.dataframe(pd.DataFrame({role: {
            "Symbol": run.symbol,
            "Data fingerprint": run.data_hash,
            "First session": run.bars["date"].iloc[0].date().isoformat(),
            "Last session": run.bars["date"].iloc[-1].date().isoformat(),
            "Holdout starts": run.bars["date"].iloc[run.holdout_index].date().isoformat(),
            "Starting capital": f"{run.settings.capital:,.2f}",
            "Fee (bps)": str(run.settings.fee_bps),
            "Slippage (bps)": str(run.settings.slippage_bps),
            "Volume cap": "Unlimited" if run.settings.max_volume_share is None else f"{run.settings.max_volume_share:.2%}",
            "Execution delay (sessions)": str(run.settings.execution_delay_sessions),
            "Engine version": run.engine_version,
        } for role, run in runs.items()}))
        st.json({role: run.params for role, run in runs.items()})
    with st.expander("Individual run metrics"):
        full = {f"{role} · Full": performance(run.result, run.settings) for role, run in runs.items()}
        holdouts = {f"{role} · Holdout": performance(run.result, run.settings, start=run.holdout_index)
                    for role, run in runs.items()}
        st.dataframe(metric_table({**full, **holdouts}))

    window_column, block_column = st.columns(2)
    window = window_column.selectbox("Evaluation window", ["holdout", "full"],
                                     format_func=lambda value: "Common holdout" if value == "holdout" else "Full overlap")
    block_size = block_column.number_input("Bootstrap block (sessions)", min_value=1, value=5, step=1)
    try:
        report = compare(candidate, baseline, ComparisonSettings(window=window, block_size=block_size))
    except ValueError as error:
        st.info(str(error))
        return
    for warning in report.summary["warnings"]:
        st.warning(warning)
    paired, period = report.summary["paired"], report.summary["window"]
    st.caption(f"{period['sessions']:,} matched sessions · {period['first_session']} to {period['last_session']}")
    first, second = st.columns(2)
    first.metric("Cumulative return difference", f"{paired['cumulative_return_difference'] * 100:+.2f} pp")
    second.metric("Mean daily return difference", f"{paired['mean_daily_return_difference'] * 10_000:+.2f} bps")
    interval = paired["mean_daily_difference_95pct_interval"]
    if interval is not None:
        st.caption(f"95% block-bootstrap interval for the daily mean · {interval[0] * 10_000:+.2f} to "
                   f"{interval[1] * 10_000:+.2f} bps · {paired['effective_block_size']} sessions per block")
    st.plotly_chart(paired_return_chart(report.daily), theme=None, config=PLOT_CONFIG,
                    key=f"paired-{left_id}-{right_id}")

    st.subheader("Execution and costs")
    fields = {
        "pnl_before_recorded_costs": "P&L before recorded costs", "net_pnl": "Net P&L", "fees": "Fees",
        "slippage": "Slippage", "filled_notional": "Filled notional",
        "fixed_fill_extra_break_even_bps": "Additional cost to break even (bps, fixed fills)",
        "fills": "Fills", "partial_orders": "Partial orders", "rejected_orders": "Rejected orders",
        "unfilled_orders": "Unfilled orders",
    }
    st.dataframe(pd.DataFrame(report.summary["execution"]).rename(index=fields, columns=str.title),
                 column_config={role: st.column_config.NumberColumn(format="localized") for role in runs})
    with st.expander("Largest daily advantages"):
        strongest = pd.DataFrame(paired["top_sessions"])
        strongest["difference_bps"] = strongest.pop("return_difference") * 10_000
        st.dataframe(strongest, hide_index=True, column_config={"difference_bps": "Daily difference (bps)"})
        residual = paired["daily_difference_sum_excluding_top_sessions"]
        st.caption(f"Sum of daily differences after excluding these sessions · {residual:+.2%}")
    st.download_button("Export comparison", lambda: export_comparison(report),
                       file_name=f"comparison-{left_id[:8]}-{right_id[:8]}.zip",
                       mime="application/zip", on_click="ignore")
    show_scenarios(candidate, baseline, window)


def portfolio_workbench() -> None:
    upload = st.file_uploader("Portfolio daily bars", type=["csv"],
                              help="Use one row per date and symbol. Price all instruments in the account currency.")
    if upload is None:
        return
    try:
        dataset = imported_data(upload.getvalue(), upload.name, float_precision="round_trip")
    except (ValueError, UnicodeError) as error:
        st.error(f"CSV import failed. {error}")
        return

    symbols = sorted(dataset.bars["symbol"].unique())
    with st.form("portfolio-setup"):
        selected = st.multiselect("Instruments", symbols, default=symbols)
        left, middle, right = st.columns(3)
        currency = left.text_input("Account currency", "USD", max_chars=3)
        capital = middle.number_input("Starting capital", min_value=1.0, value=DEFAULT_CAPITAL, step=1000.0)
        cap = right.number_input("Max fill (% of known volume)", min_value=0.0, max_value=100.0, value=None)
        fee = left.number_input("Fee (bps)", min_value=0.0, max_value=1000.0, value=DEFAULT_FEE_BPS)
        slippage = middle.number_input("Slippage (bps)", min_value=0.0, max_value=1000.0, value=DEFAULT_SLIPPAGE_BPS)
        code = st.text_area("Portfolio Python strategy", EQUAL_WEIGHT, height=180)
        params_text = st.text_area("Portfolio parameters (JSON)", "{}", height=85)
        submitted = st.form_submit_button("Run portfolio", type="primary")
    if submitted:
        st.session_state.pop("portfolio_result", None)
        try:
            params = json.loads(params_text)
            if not isinstance(params, dict):
                raise ValueError("Parameters must be a JSON object.")
            json.dumps(params, allow_nan=False)
            settings = PortfolioSettings(capital, currency.upper(), fee, slippage, None if cap is None else cap / 100)
            bars = dataset.bars.loc[dataset.bars["symbol"].isin(selected)].reset_index(drop=True)
            with st.spinner("Running portfolio…"):
                result = run_portfolio(bars, code, params, settings)
            st.session_state.portfolio_result = (dataset.sha256, bars, code, params, settings, result)
        except (Exception, SystemExit) as error:
            st.error(f"Portfolio backtest failed. {error}")
    saved = st.session_state.get("portfolio_result")
    if saved is None or saved[0] != dataset.sha256:
        return

    _, bars, code, params, settings, result = saved
    equity = result.equity
    first, second, third = st.columns(3)
    ending = equity["equity"].iloc[-1]
    first.metric("Ending equity", f"{settings.currency} {ending:,.2f}")
    second.metric("Net return", f"{ending / settings.capital - 1:+.2%}")
    third.metric("Max drawdown", f"{equity['drawdown'].min():.2%}")
    st.line_chart(equity, x="date", y=["equity", "cash"], x_label="Session", y_label=settings.currency)
    orders, fills, positions = st.tabs(["Orders", "Fills", "Position marks"])
    orders.dataframe(result.orders, hide_index=True)
    fills.dataframe(result.fills, hide_index=True)
    positions.dataframe(result.positions, hide_index=True)
    st.download_button("Export portfolio backtest", lambda: export_portfolio(bars, code, params, settings, result),
                       file_name="portfolio-backtest.zip", mime="application/zip", on_click="ignore")


st.title("Quant Workbench")
mode = st.sidebar.radio("Backtest mode", ["Single instrument", "Portfolio", "Research tools"])
if mode == "Research tools":
    research_tools()
    st.stop()
if mode == "Portfolio":
    portfolio_workbench()
    st.stop()

st.caption("Daily strategy research, backtesting, and trade analysis")
dataset, bars, settings = dataset_controls()

saved_runs = list_runs()
if "preview" not in st.session_state:
    demo = example_data()
    st.session_state.preview = make_run(
        "Moving-average crossover", demo, demo.bars, STARTER_CODE, STARTER_PARAMETERS,
        Settings(DEFAULT_CAPITAL, DEFAULT_FEE_BPS, DEFAULT_SLIPPAGE_BPS,
                 math.ceil(len(demo.bars) * DEFAULT_HOLDOUT_SHARE / 100)),
    )

with st.expander("Strategy editor"):
    st.caption("Local Python · on_bar(history, params) returns a target from 0 to 1 and a dict of chart series.")
    name = st.text_input("Experiment name", "Moving-average crossover", max_chars=100)
    code_column, params_column = st.columns([2, 1])
    code = code_column.text_area("Python strategy", STARTER_CODE, height=300)
    params_text = params_column.text_area("Parameters (JSON)", json.dumps(STARTER_PARAMETERS, indent=2), height=210)
    params_column.caption("Signals are evaluated at the close. Target changes execute at the configured session's open.")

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
