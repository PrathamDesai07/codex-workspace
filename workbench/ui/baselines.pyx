"""Interactive matched portfolio comparisons and forecast benchmarks."""

from dataclasses import asdict
from hashlib import sha256
from io import BytesIO
import json

import pandas as pd
import streamlit as st

from workbench.experiment import DEFAULT_CAPITAL, DEFAULT_FEE_BPS, DEFAULT_SLIPPAGE_BPS
from workbench.portfolio.baseline_models import ARMS, DEFAULT_COMPONENTS, BaselinePlan
from workbench.portfolio.baselines import compare_baselines, demo_bars
from workbench.portfolio.bundles import load_portfolio
from workbench.portfolio.engine import PortfolioSettings
from workbench.ui.shared import imported_data


def baseline_view():
    upload = st.file_uploader("Daily bars CSV or portfolio ZIP", type=["csv", "zip"])
    saved = None
    if upload is None:
        bars, fingerprint = demo_bars(), "synthetic-baselines-v1"
        st.caption("The example uses three synthetic instruments. Upload daily prices in one account currency to compare your market.")
    elif upload.name.lower().endswith(".zip"):
        saved = load_portfolio(BytesIO(upload.getvalue()))
        bars, fingerprint = saved.bars, saved.manifest["sha256"]
    else:
        data = imported_data(upload.getvalue(), upload.name, float_precision="round_trip")
        bars, fingerprint = data.bars, data.sha256

    if saved is None:
        defaults = PortfolioSettings(DEFAULT_CAPITAL, "USD", DEFAULT_FEE_BPS, DEFAULT_SLIPPAGE_BPS)
        settings_text = st.text_area("Capital and execution settings (JSON)", json.dumps(asdict(defaults), indent=2))
    else:
        settings_text = json.dumps(asdict(saved.settings))
        st.caption(f"Using the archived account settings · {saved.settings.capital:,.2f} {saved.settings.currency}")
    with st.expander("Model parameters and custom strategy"):
        plan_text = st.text_area("Model parameters (JSON)", json.dumps(asdict(BaselinePlan()), indent=2), height=230)
        components = st.text_area("Editable signal and sizing (trusted Python)", DEFAULT_COMPONENTS, height=250)
        st.caption("select_assets chooses instruments. size_positions assigns weights among them. Each run receives its own account.")
    key = (fingerprint, settings_text, plan_text, sha256(components.encode()).hexdigest())
    if st.button("Compare against baselines", type="primary"):
        st.session_state.pop("matched_baselines", None)
        settings = PortfolioSettings(**json.loads(settings_text))
        plan = BaselinePlan(**json.loads(plan_text))
        try:
            with st.spinner("Replaying six portfolios…"):
                result = compare_baselines(bars, settings, plan, components, saved=saved)
        except (Exception, SystemExit) as error:
            st.error(f"Baseline comparison failed. {error}")
            return
        st.session_state.matched_baselines = (key, result)
    current = st.session_state.get("matched_baselines")
    if not current or current[0] != key:
        return
    report = current[1]
    summary = report.summary
    ccy = report.settings.currency
    st.caption(f"{summary['sessions']} matched sessions · {summary['first_decision']} through {summary['end']} · {ccy}")
    effects = summary["pnl_effects"]
    for col, (field, label) in zip(st.columns(4), [
        ("signal_at_equal_weight", "Signal at equal weight"), ("sizing_under_passive", "Sizing under passive exposure"),
        ("interaction", "Interaction"), ("full_minus_passive_equal", "Full minus passive equal weight")], strict=True):
        col.metric(label, f"{effects[field]:+,.2f}")
    metrics = pd.DataFrame.from_dict(summary["metrics"], orient="index").rename(index=ARMS)
    st.dataframe(metrics.style.format({"net_return": "{:.2%}", "mean_exposure": "{:.2%}",
                                       "max_drawdown": "{:.2%}", "turnover": "{:.2f}×"}))
    st.line_chart(report.daily.set_index("date").rename(columns=ARMS), y_label=f"Equity ({ccy})")
    diffs = summary["first_order_differences"]
    idx = st.selectbox("Inspect first differing order", range(len(diffs)), format_func=lambda i:
                       ARMS[diffs[i]["baseline"]] + " → " + ARMS[diffs[i]["candidate"]])
    if diffs[idx]["first"]:
        st.json(diffs[idx]["first"])
    else:
        st.caption("The recorded order events match.")
    if "archived_strategy" in summary:
        with st.expander("Original uploaded strategy"):
            st.caption("Original holdings carry into the comparison window. Its signal and sizing have not been inferred.")
            st.dataframe(pd.DataFrame([summary["archived_strategy"]["metrics"]]), hide_index=True)
    st.subheader("Variance forecasts")
    st.caption(f"Target: sum of squared daily log returns over the next {report.plan.variance_horizon} instrument sessions. Lower QLIKE is better.")
    st.dataframe(pd.DataFrame(summary["variance"]), hide_index=True)
    st.download_button("Export comparison and replayable runs", lambda: report.export(),
                       "baseline-comparison.zip", "application/zip", on_click="ignore")
