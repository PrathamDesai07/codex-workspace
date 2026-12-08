"""Import and validate single-market daily bars."""

from workbench._frame cimport set_column

from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO

import numpy as np
import pandas as pd

PRICE_COLUMNS = ["open", "high", "low", "close"]
BAR_COLUMNS = ["date", "symbol", *PRICE_COLUMNS, "volume"]


@dataclass(frozen=True)
class Dataset:
    bars: pd.DataFrame
    source: str
    sha256: str


def read_csv(contents: bytes, source: str, *, float_precision: str | None = None) -> Dataset:
    frame = pd.read_csv(BytesIO(contents), dtype={"symbol": "string"}, keep_default_na=False,
                        float_precision=float_precision)
    if missing := set(BAR_COLUMNS) - set(frame.columns):
        raise ValueError(f"Missing columns: {', '.join(sorted(missing))}.")
    bars = frame.loc[:, BAR_COLUMNS].copy()
    dates = bars["date"].astype("string")
    if not dates.str.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}").fillna(False).all():
        raise ValueError("Dates must use YYYY-MM-DD for daily bars.")
    set_column(bars, "date", pd.to_datetime(dates, format="%Y-%m-%d", errors="raise"))
    set_column(bars, "symbol", bars["symbol"].str.strip())
    if bars.empty or bars["symbol"].fillna("").eq("").any():
        raise ValueError("Provide at least one bar and a symbol on every row.")
    if bars.duplicated(["date", "symbol"]).any():
        raise ValueError("Duplicate date and symbol pairs found.")
    for column in [*PRICE_COLUMNS, "volume"]:
        set_column(bars, column, pd.to_numeric(bars[column], errors="raise").astype(float))
    if not np.isfinite(bars[[*PRICE_COLUMNS, "volume"]]).all().all():
        raise ValueError("Prices and volume must be finite numbers.")
    if (bars[PRICE_COLUMNS] <= 0).any().any() or (bars["volume"] < 0).any():
        raise ValueError("Prices must be positive and volume must be nonnegative.")
    if (
        (bars["high"] < bars[["open", "close", "low"]].max(axis=1))
        | (bars["low"] > bars[["open", "close", "high"]].min(axis=1))
    ).any():
        raise ValueError("Every high and low must bracket the open and close.")
    bars = bars.sort_values(["date", "symbol"]).reset_index(drop=True)
    return Dataset(bars, source, sha256(contents).hexdigest())


def weekday_gaps(bars: pd.DataFrame) -> pd.DatetimeIndex:
    expected = pd.bdate_range(bars["date"].iloc[0], bars["date"].iloc[-1])
    return expected.difference(pd.DatetimeIndex(bars["date"]))


def sample_data() -> Dataset:
    rng = np.random.default_rng(42)
    dates = pd.bdate_range("2022-01-03", periods=1040)
    cycle = np.sin(np.arange(len(dates)) / 36)
    close = 100 * np.exp(np.cumsum(0.0018 * cycle + rng.normal(0, 0.010, len(dates))))
    open_price = np.r_[100, close[:-1]] * np.exp(rng.normal(0, 0.0025, len(dates)))
    spread = rng.uniform(0.001, 0.013, len(dates))
    frame = pd.DataFrame({
        "date": dates,
        "symbol": "DEMO",
        "open": open_price,
        "high": np.maximum(open_price, close) * (1 + spread),
        "low": np.minimum(open_price, close) * (1 - spread),
        "close": close,
        "volume": rng.integers(200_000, 1_500_000, len(dates)),
    })
    return read_csv(frame.to_csv(index=False).encode(), "Synthetic daily bars")
