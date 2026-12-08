"""Cached data and formatting shared by dashboard views."""

import math

import pandas as pd
import streamlit as st

from workbench.data import Dataset, read_csv, sample_data


PLOT_CONFIG = {"displaylogo": False, "scrollZoom": True}
COST_METRICS = {"Trading costs", "Net realized P&L"}


@st.cache_data
def example_data() -> Dataset:
    return sample_data()


@st.cache_data(max_entries=1)
def imported_data(contents: bytes, source: str, *, float_precision: str | None = None) -> Dataset:
    return read_csv(contents, source, float_precision=float_precision)


def format_metric(name: str, value: float) -> str:
    if not math.isfinite(value):
        return "—"
    if name == "Fills":
        return f"{value:,}"
    if name in COST_METRICS or name == "Sharpe ratio":
        return f"{value:,.2f}"
    return f"{value:.2%}"


def metric_table(windows: dict[str, dict]) -> pd.DataFrame:
    return pd.DataFrame({
        label: {name: format_metric(name, value) for name, value in metrics.items()}
        for label, metrics in windows.items()
    }).rename_axis("Metric")
