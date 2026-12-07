"""Orders, fills, cash postings, and position marks for one daily instrument."""

from dataclasses import dataclass

import pandas as pd

ORDER_COLUMNS = [
    "id", "signal_date", "fill_date", "status", "side", "target", "quantity",
    "reference_price", "fill_price", "fee", "slippage", "realized_pnl", "reason",
]
ORDER_LEDGER_COLUMNS = [
    "id", "symbol", "signal_date", "execution_date", "side", "target", "requested_quantity",
    "remaining_quantity", "volume_limit", "status", "reason",
]
FILL_COLUMNS = [
    "id", "order_id", "symbol", "fill_date", "side", "quantity", "reference_price",
    "fill_price", "fee", "slippage", "realized_pnl",
]
CASH_COLUMNS = ["date", "event", "fill_id", "cash_change", "balance"]
POSITION_COLUMNS = [
    "date", "symbol", "quantity", "average_cost", "mark_price", "market_value", "unrealized_pnl",
]
LEDGER_TABLE_NAMES = ("order_ledger", "fills", "cash", "positions")


@dataclass(frozen=True)
class LedgerTables:
    order_ledger: pd.DataFrame
    fills: pd.DataFrame
    cash: pd.DataFrame
    positions: pd.DataFrame


class DailyLedger:
    def __init__(self, capital: float, symbol: str, first_date: pd.Timestamp,
                 fee_rate: float, slippage_rate: float) -> None:
        self.symbol = symbol
        self.cash = capital
        self.quantity = 0.0
        self.average_cost = 0.0
        self.fee_rate = fee_rate
        self.slippage_rate = slippage_rate
        self._orders: list[dict] = []
        self._fills: list[dict] = []
        self._cash: list[dict] = [{
            "date": first_date, "event": "Starting capital", "fill_id": None,
            "cash_change": capital, "balance": capital,
        }]
        self._positions: list[dict] = []

    def rebalance(self, signal_date: pd.Timestamp, execution_date: pd.Timestamp,
                  target: float, open_price: float, volume_limit: float | None) -> None:
        opening_equity = self.cash + self.quantity * open_price
        gap = target * opening_equity - self.quantity * open_price
        if abs(gap) <= 1e-10:
            return

        direction = 1 if gap > 0 else -1
        side = "Buy" if direction > 0 else "Sell"
        fill_price = open_price * (1 + direction * self.slippage_rate)
        unit_cost = abs(fill_price - open_price) + fill_price * self.fee_rate
        change = gap / (open_price + direction * target * unit_cost)
        if direction > 0:
            change = min(change, self.cash / (fill_price * (1 + self.fee_rate)))
        else:
            change = max(change, -self.quantity)

        requested = abs(change)
        quantity = requested if volume_limit is None else min(requested, volume_limit)
        if quantity == 0:
            status = "Rejected"
            if requested == 0:
                reason = "No cash available" if direction > 0 else "No position available"
            else:
                reason = "Volume limit is zero"
        elif quantity < requested:
            status, reason = "Partially filled", "Volume limit reached; remainder expired at the open"
        else:
            status, reason = "Filled", ""

        order_id = len(self._orders) + 1
        self._orders.append({
            "id": order_id, "symbol": self.symbol, "signal_date": signal_date,
            "execution_date": execution_date, "side": side, "target": target,
            "requested_quantity": requested, "remaining_quantity": requested - quantity,
            "volume_limit": volume_limit, "status": status, "reason": reason,
        })
        if quantity:
            self._book_fill(order_id, execution_date, side, direction * quantity, open_price, fill_price)

    def _book_fill(self, order_id: int, date: pd.Timestamp, side: str, change: float,
                   reference_price: float, fill_price: float) -> None:
        quantity = abs(change)
        fee = quantity * fill_price * self.fee_rate
        realized = None
        if change > 0:
            self.average_cost = (self.average_cost * self.quantity + quantity * fill_price + fee) / (
                self.quantity + quantity
            )
        else:
            realized = quantity * (fill_price - self.average_cost) - fee

        previous_cash = self.cash
        self.cash = max(0.0, self.cash - change * fill_price - fee)
        self.quantity = max(0.0, self.quantity + change)
        if self.quantity == 0:
            self.average_cost = 0.0
        fill_id = len(self._fills) + 1
        self._fills.append({
            "id": fill_id, "order_id": order_id, "symbol": self.symbol, "fill_date": date,
            "side": side, "quantity": quantity, "reference_price": reference_price,
            "fill_price": fill_price, "fee": fee, "slippage": quantity * abs(fill_price - reference_price),
            "realized_pnl": realized,
        })
        self._cash.append({
            "date": date, "event": side, "fill_id": fill_id,
            "cash_change": self.cash - previous_cash, "balance": self.cash,
        })

    def mark(self, date: pd.Timestamp, close: float) -> float:
        market_value = self.quantity * close
        self._positions.append({
            "date": date, "symbol": self.symbol, "quantity": self.quantity,
            "average_cost": self.average_cost, "mark_price": close, "market_value": market_value,
            "unrealized_pnl": market_value - self.quantity * self.average_cost,
        })
        return market_value

    def record_unfilled(self, signal_date: pd.Timestamp, target: float, delay: int) -> None:
        reason = "No next bar to execute the signal" if delay == 1 else "Scheduled execution is beyond the last bar"
        self._orders.append({
            "id": len(self._orders) + 1, "symbol": self.symbol, "signal_date": signal_date,
            "target": target, "status": "Unfilled", "reason": reason,
        })

    def tables(self) -> LedgerTables:
        cash = pd.DataFrame.from_records(self._cash, columns=CASH_COLUMNS)
        cash["fill_id"] = cash["fill_id"].astype("Int64")
        return LedgerTables(
            pd.DataFrame.from_records(self._orders, columns=ORDER_LEDGER_COLUMNS),
            pd.DataFrame.from_records(self._fills, columns=FILL_COLUMNS),
            cash,
            pd.DataFrame.from_records(self._positions, columns=POSITION_COLUMNS),
        )

    def order_summary(self) -> pd.DataFrame:
        fills_by_order = {fill["order_id"]: fill for fill in self._fills}
        rows = [{**fills_by_order.get(order["id"], {}), **order} for order in self._orders]
        return pd.DataFrame.from_records(rows, columns=ORDER_COLUMNS)
