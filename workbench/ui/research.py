"""Interactive portfolio research using saved run bundles and portable examples."""

from dataclasses import asdict
from io import BytesIO
import json
from zipfile import BadZipFile

import pandas as pd
import streamlit as st

from workbench.portfolio.bundles import load_portfolio
from workbench.portfolio.conformance import CASES, run_case
from workbench.portfolio.debugger import compare_portfolios
from workbench.portfolio.engine import PortfolioSettings, run_portfolio
from workbench.portfolio.paper import reconcile
from workbench.portfolio.research import capacity_sweep, forecast_outcomes, forecast_summary
from workbench.research.observations import as_of


@st.cache_data(max_entries=4)
def example(name):
    mismatch, bundle = run_case(name)
    if mismatch:
        raise ValueError(f"The bundled {name} case differs from its expected ledger.")
    return bundle


@st.cache_data(max_entries=4)
def saved_bundle(contents):
    return load_portfolio(BytesIO(contents))


def bundle_input(label, default):
    file = st.file_uploader(label, type="zip")
    return saved_bundle(file.getvalue() if file else example(default))


def download(table, label, filename):
    st.download_button(label, table.to_csv(index=False), file_name=filename, mime="text/csv", on_click="ignore")


def debugger():
    a, b = st.columns(2)
    with a:
        left = bundle_input("Baseline portfolio ZIP", "rotation")
    with b:
        right = bundle_input("Candidate portfolio ZIP", "volume_cap")
    st.caption("Upload either run to replace its example. The examples rotate from A to B with different volume caps.")
    report = compare_portfolios(left, right)
    if report["settings"] or report["changed_inputs"]:
        with st.expander("Changed settings and inputs", expanded=True):
            st.json({key: report[key] for key in ("settings", "changed_inputs")})
    if not report["differences"]:
        st.success("All recorded events match.")
        return
    first = report["first_difference"]
    st.subheader(f"First difference · {first['date']} · {first['event']} {first['symbol']}")
    st.caption(f"{len(report['differences'])} differing events in session order")
    events = report["differences"]
    index = st.selectbox("Inspect an event", range(len(events)), format_func=lambda i:
                         f"{i + 1}. {events[i]['date']} · {events[i]['event']} · {events[i]['symbol'] or 'Account'}")
    item = events[index]
    st.dataframe(pd.DataFrame({"Baseline": item["baseline"] or {}, "Candidate": item["candidate"] or {}})
                 .astype("string"), width="stretch")
    series = pd.concat([run.result.equity.set_index("date").equity.rename(label)
                        for run, label in [(left, "Baseline"), (right, "Candidate")]], axis=1)
    if left.settings.currency == right.settings.currency:
        st.line_chart(series, y_label=f"Equity ({left.settings.currency})")
    st.download_button("Export difference report", json.dumps(report, indent=2), "differences.json",
                       "application/json", on_click="ignore")


def forecasts():
    run = bundle_input("Forecast portfolio ZIP", "rotation")
    if run.result.forecasts is None:
        st.info("This bundle has no forecast scores. Return (weights, scores_by_symbol) from on_session.")
        return
    horizon = st.number_input("Horizon in instrument sessions", min_value=1, value=1)
    cuts = st.text_input("Fixed score cutoffs (comma-separated)", "0.05")
    rows = forecast_outcomes(run, horizon, [float(v) for v in cuts.split(",") if v.strip()])
    st.dataframe(forecast_summary(rows), hide_index=True)
    st.caption("P&L measures the instrument's actual contribution over the forward window. Overlapping windows share P&L.")
    st.dataframe(rows, hide_index=True)
    download(rows, "Export opportunities", "forecasts.csv")


def capacity():
    run = bundle_input("Portfolio ZIP to rerun", "rotation")
    starting = run.settings.capital
    key = run.manifest["sha256"]
    with st.form("capacity_settings"):
        grid_text = st.text_area("Execution grid (JSON)", json.dumps(
            {"capital": [starting, starting * 2, starting * 5], "max_volume_share": [0.1, 0.5]}),
            key=f"grid-{key['settings.json']}")
        run_grid = st.form_submit_button("Run capacity sweep")
        st.caption("Runs the Python strategy embedded in the selected ZIP.")
    if run_grid:
        st.session_state.pop("capacity_result", None)
        grid = json.loads(grid_text)
        table = capacity_sweep(run, grid)
        st.session_state.capacity_result = (key, table)
    saved = st.session_state.get("capacity_result")
    if saved is None or saved[0] != key:
        return
    table = saved[1]
    threshold = st.number_input("Minimum notional fill rate (%)", min_value=0., max_value=100., value=95.)
    st.dataframe(table, hide_index=True)
    missed = table[table.fill_rate < threshold / 100]
    if not missed.empty:
        st.write(f"Lowest tested capital below the threshold in any scenario: {missed.capital.min():,.2f} {run.settings.currency}")
    chosen = st.selectbox("Inspect a scenario", table.index, format_func=lambda i:
                          f"{i + 1}. Capital {table.at[i,'capital']:,.2f} · fill rate {table.at[i,'fill_rate']:.1%}")
    selection = table.loc[chosen]
    assumptions = ["fee_bps", "slippage_bps", "max_volume_share", "execution_delay_sessions"]
    same = pd.Series(True, index=table.index)
    for col in assumptions:
        same &= table[col].isna() if pd.isna(selection[col]) else table[col].eq(selection[col])
    curve = table.loc[same].set_index("capital")[["fill_rate", "net_return"]]
    st.line_chart(curve, x_label="Starting capital", y_label="Fraction")
    if st.button("Replay selected scenario and inspect orders"):
        settings = {k: selection[k] for k in asdict(run.settings)}
        settings["execution_delay_sessions"] = int(settings["execution_delay_sessions"])
        if pd.isna(settings["max_volume_share"]):
            settings["max_volume_share"] = None
        result = run_portfolio(run.bars, run.files["strategy.py"].decode(), json.loads(run.files["parameters.json"]),
                               PortfolioSettings(**settings))
        st.dataframe(result.orders, hide_index=True)
    download(table, "Export capacity scenarios", "capacity.csv")


def observations():
    run = bundle_input("Decision portfolio ZIP", "rotation")
    orders = run.result.orders
    if orders.empty:
        st.info("This portfolio has no target changes to inspect.")
        return
    choice = st.selectbox("Decision to inspect", list(orders.itertuples(index=False)), format_func=lambda row:
                          f"{row.signal_date:%Y-%m-%d} · {row.symbol} · target {row.target:.1%}")
    upload = st.file_uploader("Observation revisions CSV", type="csv")
    at = st.text_input("Decision instant (time and UTC offset)", "16:00:00-05:00",
                       help="Daily runs record a session date. Supply the clock time at the decision venue.")
    stamp = f"{choice.signal_date:%Y-%m-%d}T{at}"
    source = upload if upload else CASES / "observations.csv"
    rows = as_of(pd.read_csv(source, dtype=str, keep_default_na=False), stamp)
    st.caption(f"Cutoff {stamp} · {upload.name if upload else 'Bundled example observations'}")
    st.dataframe(rows, hide_index=True)
    download(rows, "Export as-of observations", "observations.csv")


def paper():
    run = bundle_input("Simulated portfolio ZIP", "rotation")
    fills = run.result.fills.set_index("order_id")
    cols = ["signal_date", "symbol", "target", "status", "execution_date", "side", "filled_quantity"]
    template = run.result.orders[cols].assign(fill_price=run.result.orders.id.map(fills.price))
    download(template, "Download simulation in paper CSV format", "simulated-orders.csv")
    upload = st.file_uploader("Normalized paper orders CSV", type="csv")
    if upload:
        table = reconcile(run.result, pd.read_csv(upload, dtype=str, keep_default_na=False))
        mismatches = table[table.difference != "Match"]
        st.metric("Mismatched decisions", len(mismatches))
        if not mismatches.empty:
            first = mismatches.iloc[0]
            st.write(f"Earliest differing signal: {first.signal_date:%Y-%m-%d} · {first.symbol} · {first.difference}")
        st.dataframe(table, hide_index=True)
        download(table, "Export reconciliation", "reconciliation.csv")


def research_tools():
    views = {"Backtest debugger": debugger, "Forecasts and P&L": forecasts, "Capacity": capacity,
             "Point-in-time data": observations, "Paper reconciliation": paper}
    selected = st.sidebar.selectbox("Research tool", views.keys())
    st.header(selected)
    try:
        views[selected]()
    except (BadZipFile, ValueError, KeyError, OSError, TypeError, OverflowError) as error:
        st.error(str(error))
