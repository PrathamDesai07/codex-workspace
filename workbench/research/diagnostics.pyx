"""Position episodes and marked excursions from recorded daily backtests."""

from workbench._frame cimport set_column

from dataclasses import dataclass
from io import BytesIO
import json
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np
import pandas as pd

from workbench.storage import Experiment


EPISODE_COLUMNS = [
    "episode_id", "status", "entry_date", "exit_date", "last_session", "sessions",
    "fills", "remaining_shares", "entry_notional", "net_pnl", "mae", "mfe", "fees",
    "slippage", "net_pnl_bps", "mae_bps", "mfe_bps",
]
PATH_COLUMNS = [
    "episode_id", "date", "event", "fill_id", "price", "shares", "net_pnl", "net_pnl_bps",
]
EPISODE_FILL_COLUMNS = [
    "episode_id", "id", "order_id", "fill_date", "side", "quantity", "reference_price",
    "fill_price", "fee", "slippage", "realized_pnl",
]


@dataclass(frozen=True)
class TradeDiagnostics:
    episodes: pd.DataFrame
    path: pd.DataFrame
    fills: pd.DataFrame


def trade_diagnostics(run: Experiment) -> TradeDiagnostics:
    equity = run.result.equity
    ledger = run.result.ledger
    if ledger is None:
        # Older snapshots store the same fills inline in the order summary.
        fills = run.result.orders.loc[run.result.orders["fill_date"].notna()].copy()
        set_column(fills, "order_id", fills["id"])
    else:
        fills = ledger.fills

    if fills["fill_date"].duplicated().any():
        raise ValueError("Trade diagnostics require at most one fill per daily session.")
    fills_by_date = {fill["fill_date"]: fill for fill in fills.to_dict("records")}
    closes = run.bars.set_index("date")["close"]

    invested = equity["shares"].gt(0).to_numpy()
    previously_invested = np.r_[False, invested[:-1]]
    entries = np.flatnonzero(invested & ~previously_invested)
    exits = np.flatnonzero(~invested & previously_invested)
    if len(entries) > len(exits):
        exits = np.r_[exits, len(equity) - 1]

    episodes, points, linked_fills = [], [], []
    for episode_id, (start, stop) in enumerate(zip(entries, exits, strict=True), 1):
        marks = equity.iloc[start:stop + 1]
        entry_date, last_session = marks["date"].iloc[[0, -1]]
        closed = not invested[stop]
        entry = fills_by_date.get(entry_date)
        if entry is None or (closed and last_session not in fills_by_date):
            raise ValueError("The position boundaries cannot be matched to entry and exit fills.")
        start_cash = float(equity["cash"].iloc[start - 1]) if start else run.settings.capital
        entry_notional = entry["quantity"] * entry["fill_price"]
        episode_points, episode_fills = [], []

        for mark in marks.itertuples(index=False):
            fill = fills_by_date.get(mark.date)
            if fill is not None:
                label = "Buy fill" if fill["side"] == "Buy" else "Sell fill"
                pnl = (mark.cash - start_cash) + mark.shares * fill["fill_price"]
                episode_points.append({
                    "episode_id": episode_id, "date": mark.date, "event": label,
                    "fill_id": fill["id"], "price": fill["fill_price"], "shares": mark.shares,
                    "net_pnl": pnl,
                })
                episode_fills.append({**fill, "episode_id": episode_id})

            if mark.shares > 0:
                close = float(closes.at[mark.date])
                episode_points.append({
                    "episode_id": episode_id, "date": mark.date, "event": "Close mark",
                    "price": close, "shares": mark.shares,
                    "net_pnl": (mark.cash - start_cash) + mark.shares * close,
                })

        pnl_path = [point["net_pnl"] for point in episode_points]
        net = pnl_path[-1]
        mae, mfe = max(0.0, -min(pnl_path)), max(0.0, max(pnl_path))
        scale = 10_000 / entry_notional
        for point in episode_points:
            point["net_pnl_bps"] = point["net_pnl"] * scale
        episodes.append({
            "episode_id": episode_id, "status": "Closed" if closed else "Open",
            "entry_date": entry_date, "exit_date": last_session if closed else pd.NaT,
            "last_session": last_session, "sessions": len(marks), "fills": len(episode_fills),
            "remaining_shares": marks["shares"].iloc[-1], "entry_notional": entry_notional,
            "net_pnl": net, "mae": mae, "mfe": mfe, "fees": sum(fill["fee"] for fill in episode_fills),
            "slippage": sum(fill["slippage"] for fill in episode_fills),
            "net_pnl_bps": net * scale, "mae_bps": mae * scale, "mfe_bps": mfe * scale,
        })
        points.extend(episode_points)
        linked_fills.extend(episode_fills)

    path = pd.DataFrame.from_records(points, columns=PATH_COLUMNS)
    set_column(path, "fill_id", path["fill_id"].astype("Int64"))
    return TradeDiagnostics(
        pd.DataFrame.from_records(episodes, columns=EPISODE_COLUMNS),
        path,
        pd.DataFrame.from_records(linked_fills, columns=EPISODE_FILL_COLUMNS),
    )


def export_trade_diagnostics(run: Experiment, report: TradeDiagnostics, episode_ids: list[int]) -> bytes:
    manifest = {
        "diagnostics_version": 1,
        "run_id": run.id,
        "engine_version": run.engine_version,
        "symbol": run.symbol,
        "data_sha256": run.data_hash,
        "episode_ids": episode_ids,
        "marking": "Post-fill marks and observed daily closes while invested",
        "normalization": "Basis points of first entry fill notional",
    }
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as bundle:
        bundle.writestr("trade_diagnostics.json", json.dumps(manifest, indent=2))
        for name in ("episodes", "path", "fills"):
            table = getattr(report, name)
            filtered = table.loc[table["episode_id"].isin(episode_ids)]
            bundle.writestr(f"{name}.csv", filtered.to_csv(index=False))
    return output.getvalue()
