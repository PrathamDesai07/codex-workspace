"""Walk-forward controls and results for the single-instrument dashboard."""

import json

import streamlit as st

from workbench.research.walk_forward import WalkForwardPlan, export_walk_forward, run_walk_forward


def walk_forward_view(dataset, bars, settings, name, code, params_text):
    st.subheader("Walk-forward testing")
    st.caption("Choose parameters on each validation window and trade the next test window in one continuous account.")
    if len(bars) < 3:
        st.info("Select at least three sessions for training, validation and testing.")
        return
    mode = st.radio("Training window", ["rolling", "expanding"], horizontal=True,
                    help="Rolling keeps a fixed training length. Expanding retains the first training session.")
    train, validation, test, gap = st.columns(4)
    train_size = train.number_input("Training sessions", min_value=1, value=min(252, max(1, len(bars) // 2)))
    validation_size = validation.number_input("Validation sessions", min_value=1, value=min(63, max(1, len(bars) // 4)))
    test_size = test.number_input("Test sessions per fold", min_value=1, value=min(63, max(1, len(bars) // 4)))
    gap_size = gap.number_input("Gap before test (sessions)", min_value=0, value=0)
    grid_text = st.text_area("Parameter grid (JSON)", '{"fast": [10, 20], "slow": [40, 60]}')
    plan = WalkForwardPlan(train_size, validation_size, test_size, mode, gap_size)
    inputs = (dataset.sha256, str(bars["symbol"].iloc[0]), bars["date"].iloc[0], bars["date"].iloc[-1],
              name, code, params_text, grid_text, settings, plan)
    if st.session_state.get("walk_forward_inputs") != inputs:
        st.session_state.pop("walk_forward_report", None)
    if st.button("Run walk-forward test", type="primary"):
        st.session_state.pop("walk_forward_report", None)
        try:
            with st.spinner("Evaluating walk-forward folds…"):
                report = run_walk_forward(name, bars, code, json.loads(params_text), json.loads(grid_text), settings, plan)
            st.session_state.walk_forward_report = report
            st.session_state.walk_forward_inputs = inputs
        except (Exception, SystemExit) as error:
            st.error(f"Walk-forward test failed. {error}")
    report = st.session_state.get("walk_forward_report")
    if report is None:
        return
    summary = report.manifest["summary"]
    st.subheader("Out-of-sample results")
    st.caption(f'{report.manifest["fold_count"]} folds · {report.manifest["test_sessions"]} sessions · '
               f'{report.manifest["first_test"]} to {report.manifest["last_test"]}')
    net, drawdown, costs, fills = st.columns(4)
    net.metric("Net return", f'{summary["Net return"]:.2%}')
    drawdown.metric("Max drawdown", f'{summary["Max drawdown"]:.2%}')
    costs.metric("Trading costs", f'{summary["Trading costs"]:,.2f}')
    fills.metric("Fills", summary["Fills"])
    st.line_chart(report.equity.set_index("date")[["equity", "benchmark"]], y_label="Account value")
    st.caption("The benchmark tracks frictionless buy-and-hold from the close before testing began.")
    st.dataframe(report.folds.style.format({"validation_return": "{:.2%}", "test_return": "{:.2%}",
                                            "max_drawdown": "{:.2%}", "trading_costs": "{:,.2f}"}), hide_index=True)
    st.download_button("Download walk-forward report", lambda: export_walk_forward(report),
                       file_name="walk-forward.zip", mime="application/zip", on_click="ignore")
