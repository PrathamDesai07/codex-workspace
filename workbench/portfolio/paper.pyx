"""Reconcile broker-normalized daily executions with saved portfolio decisions."""

from workbench._frame cimport set_column

from math import isclose

import numpy as np
import pandas as pd

KEY = ["signal_date", "symbol"]
FIELDS = ["target", "status", "execution_date", "side", "filled_quantity", "fill_price"]
STATUSES = {"Filled", "Partially filled", "Rejected", "No trade", "Unfilled", "Superseded"}


def reconcile(result, paper):
    if set(KEY + FIELDS) - set(paper):
        raise ValueError(f"Paper CSV must contain {', '.join(KEY + FIELDS)}.")
    actual = paper[KEY + FIELDS].copy().replace("", None)
    if actual[KEY + ["status", "target"]].isna().any().any() or not actual.status.isin(STATUSES).all():
        raise ValueError("Supply a signal date, symbol, target and valid order status on every row.")
    for col in ["signal_date", "execution_date"]:
        set_column(actual, col, pd.to_datetime(actual[col], format="%Y-%m-%d"))
    for col in ["target", "filled_quantity", "fill_price"]:
        set_column(actual, col, pd.to_numeric(actual[col]))
        if not np.isfinite(actual[col].dropna()).all():
            raise ValueError(f"Non-finite paper value in {col}.")
    if actual.duplicated(KEY).any():
        raise ValueError("Aggregate partial fills to one row per signal date and symbol using quantity-weighted price.")
    filled = actual.status.isin(["Filled", "Partially filled"])
    if (not actual.target.between(0, 1).all() or actual.filled_quantity.dropna().lt(0).any()
            or not actual.loc[filled, "filled_quantity"].gt(0).all()
            or not actual.loc[filled, "fill_price"].gt(0).all()
            or not actual.loc[filled, "side"].isin(["Buy", "Sell"]).all()
            or actual.loc[filled, "execution_date"].isna().any()
            or actual.loc[~filled, "filled_quantity"].fillna(0).ne(0).any()
            or (actual.execution_date < actual.signal_date).any()):
        raise ValueError("Inconsistent paper targets, dates or fill details.")
    prices = result.fills.set_index("order_id").price
    simulated = result.orders.assign(fill_price=result.orders.id.map(prices))[KEY + FIELDS].replace("", None)
    merged = simulated.merge(actual, on=KEY, how="outer", indicator=True,
                             suffixes=("_sim", "_paper"), validate="one_to_one").sort_values(KEY)
    def mismatches(row):
        if row["_merge"] == "left_only":
            return "Missing paper record"
        if row["_merge"] == "right_only":
            return "Paper-only record"
        differences = []
        for field in FIELDS:
            a, b = row[field + "_sim"], row[field + "_paper"]
            if pd.isna(a) or pd.isna(b):
                same = pd.isna(a) and pd.isna(b)
            else:
                same = isclose(a, b, rel_tol=1e-9, abs_tol=1e-9) if field in (
                    "target", "filled_quantity", "fill_price") else a == b
            if not same:
                differences.append(field)
        return ", ".join(differences) or "Match"
    set_column(merged, "difference", [mismatches(row) for row in merged.to_dict("records")])
    return merged.drop(columns="_merge").reset_index(drop=True)
