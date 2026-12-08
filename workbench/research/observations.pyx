"""Inspect revisions to historical observations at a timezone-aware decision instant."""

from workbench._frame cimport set_column

import pandas as pd

IDENTITY = ["source", "symbol", "field", "observed_at"]


def instant(value):
    stamp = pd.Timestamp(value)
    if pd.isna(stamp) or stamp.tzinfo is None:
        raise ValueError("Use a timestamp with a timezone or UTC offset.")
    return stamp.tz_convert("UTC")


def as_of(observations: pd.DataFrame, decision: str) -> pd.DataFrame:
    cutoff = instant(decision)
    fields = [*IDENTITY, "available_at", "value"]
    if set(fields) - set(observations):
        raise ValueError(f"Expected observation columns {', '.join(fields)}.")
    data = observations[fields].copy()
    if data[IDENTITY[:3]].isna().any().any() or data[IDENTITY[:3]].apply(
        lambda column: column.astype(str).str.strip().eq("").any()
    ).any():
        raise ValueError("Each observation needs a source, symbol and field.")
    set_column(data, "observed_at", pd.to_datetime(data.observed_at.map(instant), utc=True))
    set_column(data, "available_at", pd.to_datetime(data.available_at.map(
        lambda v: pd.NaT if pd.isna(v) or str(v).strip() == "" else instant(v)), utc=True))
    known = data.available_at.notna()
    if data.loc[known].duplicated([*IDENTITY, "available_at"]).any():
        raise ValueError("Ambiguous revisions with identical identity and availability time.")
    data = data[data.observed_at <= cutoff].sort_values([*IDENTITY, "available_at"]).copy()
    set_column(data, "status", "Later release")
    visible = data.available_at <= cutoff
    data.loc[visible, "status"] = "Earlier revision"
    current = data[visible].drop_duplicates(IDENTITY, keep="last")
    data.loc[current.index, "status"] = "Available"
    data.loc[data.available_at.isna(), "status"] = "Unknown availability"
    data.loc[~visible, "value"] = None
    return data.reset_index(drop=True)
