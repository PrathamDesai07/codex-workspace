"""Fill inspection and position episode diagnostics."""

import pandas as pd
import streamlit as st

from workbench.research.diagnostics import export_trade_diagnostics, trade_diagnostics
from workbench.storage import Experiment
from workbench.ui.charts import episode_chart, excursion_chart, price_chart
from workbench.ui.shared import PLOT_CONFIG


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
