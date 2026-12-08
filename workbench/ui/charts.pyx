"""Plotly charts for backtest results and order inspection."""

import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from workbench.storage import Experiment

MINT = "#62E6B8"
BLUE = "#8BAEFF"
CORAL = "#FF817E"
GOLD = "#F6C77C"
PURPLE = "#C3A4FF"


def style(figure: go.Figure, height: int = 400) -> go.Figure:
    figure.update_layout(
        height=height, margin=dict(l=64, r=14, t=36, b=36),
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        font_color="#C6D0E0",
        legend=dict(orientation="h", x=0, y=1.02, yanchor="bottom"),
    )
    figure.update_xaxes(automargin=True, gridcolor="#253247", showspikes=True, spikecolor="#64748B")
    figure.update_yaxes(automargin=True, gridcolor="#253247", zerolinecolor="#314258")
    return figure


def shade_holdout(figure: go.Figure, run: Experiment) -> None:
    figure.add_vrect(
        x0=run.bars["date"].iloc[run.holdout_index], x1=run.bars["date"].iloc[-1],
        fillcolor=BLUE, opacity=0.09, line_width=0, layer="below",
    )


def equity_chart(run: Experiment) -> go.Figure:
    equity = run.result.equity
    figure = go.Figure()
    for column, name, color in [
        ("equity", "Strategy", MINT), ("benchmark", "Buy and hold", BLUE),
    ]:
        figure.add_scatter(
            x=equity["date"], y=equity[column], name=name, mode="lines",
            line=dict(color=color, width=2),
        )
    shade_holdout(figure, run)
    figure.update_layout(hovermode="x unified", yaxis_tickformat=",.0f")
    return style(figure, 365)


def risk_chart(run: Experiment) -> go.Figure:
    equity = run.result.equity
    figure = make_subplots(rows=2, cols=1, shared_xaxes=True, vertical_spacing=0.11)
    for row, column, name, color in [
        (1, "drawdown", "Drawdown", CORAL), (2, "exposure", "Exposure", MINT),
    ]:
        figure.add_scatter(
            x=equity["date"], y=equity[column], name=name, mode="lines",
            fill="tozeroy", line=dict(color=color, width=1.5), row=row, col=1,
        )
        figure.update_yaxes(tickformat=".0%", row=row, col=1)
    shade_holdout(figure, run)
    figure.update_layout(hovermode="x unified")
    return style(figure, 265)


def price_chart(run: Experiment, overlays: list[str], lower_panel: str) -> go.Figure:
    bars, signals, orders = run.bars, run.result.signals, run.result.orders
    has_panel = lower_panel != "None"
    figure = make_subplots(
        rows=2 if has_panel else 1, cols=1, shared_xaxes=True,
        row_heights=[0.75, 0.25] if has_panel else [1], vertical_spacing=0.07,
    )
    figure.add_trace(go.Candlestick(
        x=bars["date"], open=bars["open"], high=bars["high"],
        low=bars["low"], close=bars["close"], name=run.symbol,
        increasing_line_color=MINT, decreasing_line_color=CORAL,
    ), row=1, col=1)
    for index, name in enumerate(overlays):
        color = [BLUE, GOLD, PURPLE][index % 3]
        figure.add_scatter(x=signals["date"], y=signals[name], name=name,
                           mode="lines", line=dict(color=color, width=1.5), row=1, col=1)
    fills = orders.loc[orders["fill_date"].notna()] if run.result.ledger is None else run.result.ledger.fills
    order_id = "id" if run.result.ledger is None else "order_id"
    for side, symbol, color in [("Buy", "triangle-up", MINT), ("Sell", "triangle-down", CORAL)]:
        side_fills = fills.loc[fills["side"] == side]
        figure.add_scatter(
            x=side_fills["fill_date"], y=side_fills["fill_price"], customdata=side_fills[order_id].tolist(),
            name=f"{side} fills", mode="markers",
            marker=dict(symbol=symbol, color=color, size=12, line=dict(color="#10151F", width=1)),
            hovertemplate=f"{side} #%{{customdata}}<br>Fill %{{y:,.2f}}<extra></extra>",
            row=1, col=1,
        )
    if lower_panel == "Volume":
        figure.add_bar(x=bars["date"], y=bars["volume"], name="Volume",
                       marker_color="#4C6389", row=2, col=1)
    elif lower_panel == "Target allocation":
        figure.add_scatter(
            x=signals["date"], y=signals["target"], name="Target", mode="lines",
            line=dict(color=GOLD, shape="hv"), row=2, col=1,
        )
        figure.update_yaxes(tickformat=".0%", row=2, col=1)
    elif has_panel:
        name = lower_panel.removeprefix("Series: ")
        figure.add_scatter(x=signals["date"], y=signals[name], name=name,
                           mode="lines", line=dict(color=GOLD), row=2, col=1)

    figure.update_xaxes(rangeslider_visible=False)
    shade_holdout(figure, run)
    return style(figure, 515 if has_panel else 420)


def compatible(left: Experiment, right: Experiment) -> bool:
    return left.symbol == right.symbol and left.bars.equals(right.bars)


def scenario_heatmap(scenarios: pd.DataFrame) -> go.Figure:
    values = scenarios.assign(
        volume=scenarios["max_volume_share"].map(lambda value: "Unlimited" if pd.isna(value) else str(float(value))),
        fee=scenarios["fee_bps"].map(lambda value: str(float(value))),
        difference_pp=scenarios["cumulative_return_difference"] * 100,
    )
    values = values.pivot(index="volume", columns="fee", values="difference_pp").reindex(
        index=values["volume"].unique(), columns=values["fee"].unique(),
    )
    scale = max(float(values.abs().max().max()), 0.01)
    figure = go.Figure(go.Heatmap(
        x=values.columns, y=values.index, z=values.to_numpy(),
        zmin=-scale, zmax=scale, colorscale=[(0, "#9B3641"), (0.5, "#273244"), (1, "#167361")],
        colorbar=dict(title="pp"), texttemplate="%{z:+.2f}",
        hovertemplate="Fee %{x} bps<br>Volume fraction %{y}<br>Candidate − baseline %{z:+.2f} pp<extra></extra>",
    ))
    figure.update_xaxes(title="Fee (bps)", type="category")
    figure.update_yaxes(title="Signal-session volume fraction", type="category")
    return style(figure, 330)


def comparison_chart(left: Experiment, right: Experiment) -> go.Figure:
    figure = go.Figure()
    for label, run, color in [("A", left, MINT), ("B", right, BLUE)]:
        equity = run.result.equity
        figure.add_scatter(
            x=equity["date"], y=equity["equity"] / run.settings.capital - 1,
            name=f"{label} · {run.name}", mode="lines", line=dict(color=color, width=2),
        )
    if left.holdout_index == right.holdout_index:
        shade_holdout(figure, left)
    figure.update_layout(hovermode="x unified", yaxis_tickformat=".1%")
    return style(figure, 365)


def paired_return_chart(daily: pd.DataFrame) -> go.Figure:
    figure = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.7, 0.3],
                           vertical_spacing=0.09)
    for field, name, color in [
        ("candidate_cumulative_return", "Candidate", MINT),
        ("baseline_cumulative_return", "Baseline", BLUE),
        ("cumulative_return_difference", "Difference", GOLD),
    ]:
        figure.add_scatter(x=daily["date"], y=daily[field], name=name, mode="lines",
                           line=dict(color=color), row=1, col=1)
    colors = [MINT if gap >= 0 else CORAL for gap in daily["return_difference"]]
    figure.add_bar(x=daily["date"], y=daily["return_difference"], name="Daily difference",
                   marker_color=colors, row=2, col=1)
    figure.update_yaxes(title_text="Cumulative return", tickformat=".1%", row=1, col=1)
    figure.update_yaxes(title_text="Daily gap", tickformat=".1%", row=2, col=1)
    figure.update_layout(hovermode="x unified")
    return style(figure, 460)


def excursion_chart(episodes: pd.DataFrame, *, normalized: bool) -> go.Figure:
    suffix = "_bps" if normalized else ""
    unit = "bps of entry notional" if normalized else "account currency"
    figure = go.Figure()
    for status, marker in [("Closed", "circle"), ("Open", "diamond")]:
        rows = episodes.loc[episodes["status"] == status]
        if rows.empty:
            continue
        hover = rows.assign(entry=rows["entry_date"].dt.strftime("%Y-%m-%d"))
        figure.add_scatter(
            x=rows[f"mae{suffix}"], y=rows[f"mfe{suffix}"], mode="markers", name=status,
            customdata=hover[["episode_id", "entry", f"net_pnl{suffix}"]].to_numpy(),
            marker=dict(symbol=marker, size=10, color=rows[f"net_pnl{suffix}"], coloraxis="coloraxis"),
            hovertemplate=("Episode %{customdata[0]} · " + status + "<br>Entry %{customdata[1]}"
                           "<br>MAE %{x:,.2f}<br>MFE %{y:,.2f}<br>Net P&L %{customdata[2]:+,.2f}<extra></extra>"),
        )
    figure.update_layout(coloraxis=dict(colorscale=[(0, CORAL), (0.5, "#999DA8"), (1, MINT)],
                                        cmid=0, colorbar=dict(title="Net P&L")))
    figure.update_xaxes(title_text=f"Maximum adverse excursion ({unit})", rangemode="tozero")
    figure.update_yaxes(title_text=f"Maximum favorable excursion ({unit})", rangemode="tozero")
    return style(figure, 410)


def episode_chart(bars: pd.DataFrame, path: pd.DataFrame, *, normalized: bool) -> go.Figure:
    pnl = "net_pnl_bps" if normalized else "net_pnl"
    figure = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.6, 0.4],
                           vertical_spacing=0.09)
    visible = bars.loc[bars["date"].isin(path.loc[path["event"] == "Close mark", "date"])]
    figure.add_trace(go.Candlestick(
        x=visible["date"], open=visible["open"], high=visible["high"],
        low=visible["low"], close=visible["close"], name="Price",
        increasing_line_color=MINT, decreasing_line_color=CORAL,
    ), row=1, col=1)
    for event, color, symbol in [("Buy fill", MINT, "triangle-up"), ("Sell fill", CORAL, "triangle-down")]:
        fills = path.loc[path["event"] == event]
        figure.add_scatter(x=fills["date"], y=fills["price"], mode="markers", name=event,
                           marker=dict(color=color, symbol=symbol, size=11), row=1, col=1)
    figure.add_scatter(x=path["date"], y=path[pnl], mode="lines+markers", name="Net P&L",
                       text=path["event"], line=dict(color=GOLD),
                       hovertemplate="%{text}<br>%{x|%Y-%m-%d}<br>Net P&L %{y:+,.2f}<extra></extra>",
                       row=2, col=1)
    figure.update_xaxes(rangeslider_visible=False)
    figure.update_yaxes(title_text="Price", row=1, col=1)
    figure.update_yaxes(title_text="Net P&L (bps)" if normalized else "Net P&L", row=2, col=1)
    return style(figure, 450)
