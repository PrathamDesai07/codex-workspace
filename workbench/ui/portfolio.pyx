"""Shared-cash portfolio setup and results."""

import json

import streamlit as st

from workbench.experiment import DEFAULT_CAPITAL, DEFAULT_FEE_BPS, DEFAULT_SLIPPAGE_BPS
from workbench.portfolio.bundles import export_portfolio
from workbench.portfolio.engine import EQUAL_WEIGHT, PortfolioSettings, run_portfolio
from workbench.ui.shared import imported_data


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
