"""Matched experiment and execution scenario views."""

from workbench._frame cimport set_column

import json

import pandas as pd
import streamlit as st

from workbench.engine import performance
from workbench.research.comparison import ComparisonSettings, compare, export_comparison
from workbench.research.scenarios import MAX_SCENARIOS, export_scenarios, run_scenarios
from workbench.storage import Experiment, load
from workbench.ui.charts import paired_return_chart, scenario_heatmap
from workbench.ui.shared import PLOT_CONFIG, metric_table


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
    with st.expander("Research evidence"):
        evidence = report.summary["evidence"]
        if evidence["recorded_trials"] is not None:
            st.write(f"Selected trial {evidence['selected_trial']} of {evidence['recorded_trials']} · "
                     f"{evidence['failed_trials']} failed · objective: {evidence['selection_objective']}")
        else:
            st.caption("This candidate has no saved selection grid.")
        st.write("Candidate parameters", evidence["parameters"])
        if evidence["selection_windows"]:
            st.write("Selection dates", evidence["selection_windows"])
        st.write(f"Matched net P&L · candidate {evidence['candidate_net_pnl']:,.2f} · "
                 f"baseline {evidence['baseline_net_pnl']:,.2f}")
        st.write(f"Sum of paired daily excess returns after dropping the strongest "
                 f"{evidence['largest_sessions_removed']} sessions: {evidence['sum_daily_excess_returns_excluding_largest']:+.2%}")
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
        set_column(strongest, "difference_bps", strongest.pop("return_difference") * 10_000)
        st.dataframe(strongest, hide_index=True, column_config={"difference_bps": "Daily difference (bps)"})
        residual = paired["daily_difference_sum_excluding_top_sessions"]
        st.caption(f"Sum of daily differences after excluding these sessions · {residual:+.2%}")
    st.download_button("Export comparison", lambda: export_comparison(report),
                       file_name=f"comparison-{left_id[:8]}-{right_id[:8]}.zip",
                       mime="application/zip", on_click="ignore")
    show_scenarios(candidate, baseline, window)
