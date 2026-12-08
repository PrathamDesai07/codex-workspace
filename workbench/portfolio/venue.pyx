"""Chronological replay of timestamped cash-equity orders in native currencies."""

from collections import defaultdict
from decimal import Decimal, InvalidOperation
from itertools import groupby
import json
import re

import pandas as pd


def instant(value):
    stamp = pd.Timestamp(value)
    if pd.isna(stamp) or stamp.tzinfo is None:
        raise ValueError("Use ISO timestamps with an explicit UTC offset.")
    return stamp.tz_convert("UTC")


def number(value, *, positive=False):
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"Invalid amount: {value}") from exc
    if not result.is_finite() or result < 0 or (positive and not result):
        raise ValueError("Amounts must be finite and nonnegative, with positive prices and quantities.")
    return result


def currency(value):
    if not isinstance(value, str) or not re.fullmatch("[A-Z]{3}", value):
        raise ValueError("Use three uppercase letters for each currency.")
    return value


def parse_tape(plan, base, instruments):
    tape = []
    seen = set()
    order_ids = set()
    for kind in ("fx", "quotes", "orders"):
        records = plan.get(kind, [])
        if not isinstance(records, list) or not all(isinstance(row, dict) for row in records):
            raise ValueError(f"{kind} must be an array of event objects.")
        for original in records:
            row = dict(original)
            at = instant(row["at"])
            if kind == "orders":
                symbol, identity = row["symbol"], row["id"]
                if not isinstance(identity, str) or not identity.strip() or identity in order_ids:
                    raise ValueError("Each order needs a unique nonempty string ID.")
                order_ids.add(identity)
                if symbol not in instruments or row["side"] not in {"buy", "sell"}:
                    raise ValueError("Orders require a declared instrument and a buy or sell side.")
                row["quantity"] = number(row["quantity"], positive=True)
            else:
                identity = row["symbol"] if kind == "quotes" else currency(row["currency"])
                if (kind == "quotes" and identity not in instruments) or (kind == "fx" and identity == base):
                    raise ValueError("Quote instrument or FX currency is inconsistent with the account.")
                row["bid"], row["ask"] = (number(row[key], positive=True) for key in ("bid", "ask"))
                row["observed_at"] = instant(row.get("observed_at", row["at"]))
                if row["bid"] > row["ask"] or row["observed_at"] > at:
                    raise ValueError("Quotes require bid <= ask and observation at or before availability.")
                if kind == "quotes":
                    row["settles_at"] = instant(row.get("settles_at", row["at"]))
                    if row["settles_at"] < at:
                        raise ValueError("Settlement cannot precede execution.")
            key = (at, kind, identity)
            if key in seen:
                raise ValueError(f"Ambiguous duplicate event at {at}: {identity}")
            seen.add(key)
            row["at"] = at
            tape.append((at, kind, identity, row))
    if not tape:
        raise ValueError("Supply at least one timestamped event.")
    return sorted(tape, key=lambda event: event[:3])


class VenueAccount:
    def __init__(self, plan):
        if not isinstance(plan, dict) or not all(isinstance(plan.get(k), dict) for k in ("instruments", "cash")):
            raise ValueError("Supply a venue plan with instruments and starting cash maps.")
        self.base = currency(plan["base_currency"])
        self.cash = defaultdict(Decimal, {currency(k): number(v) for k, v in plan["cash"].items()})
        self.instruments = {k: currency(v) for k, v in plan["instruments"].items()}
        self.fee = number(plan.get("fee_bps", 0)) / 10000
        if self.fee >= 1:
            raise ValueError("Fees must be below 10000 bps.")
        self.max_age = pd.to_timedelta(float(number(plan["max_age_seconds"])), unit="s")
        self.holdings = defaultdict(Decimal)
        self.receivables = defaultdict(list)
        self.fx, self.quotes = {}, {}
        self.events = []

    def log(self, at, event, **fields):
        self.events.append({"at": at.isoformat(), "event": event, **fields})

    def settle(self, at):
        for ccy, amount, order_id in self.receivables.pop(at, []):
            self.cash[ccy] += amount
            self.log(at, "settlement", order_id=order_id, currency=ccy, amount=amount,
                     settled_cash=self.cash[ccy])

    def attempt(self, at, order, quote):
        symbol, side, qty = order["symbol"], order["side"], order["quantity"]
        ccy = self.instruments[symbol]
        price = quote["ask"] if side == "buy" else quote["bid"]
        gross, fee = qty * price, qty * price * self.fee
        details = dict(order_id=order["id"], decision_at=order["at"].isoformat(), symbol=symbol, side=side,
                       quantity=qty, currency=ccy, price=price, quote_observed_at=quote["observed_at"].isoformat(),
                       quote_age_seconds=(at - quote["observed_at"]).total_seconds(),
                       native_cash_before=self.cash[ccy], base_cash_before=self.cash[self.base])
        reason = None
        if side == "sell":
            if self.holdings[symbol] < qty:
                reason = "Insufficient holdings"
            else:
                self.holdings[symbol] -= qty
                self.receivables[quote["settles_at"]].append((ccy, gross - fee, order["id"]))
        else:
            needed = max(Decimal(0), gross + fee - self.cash[ccy])
            if needed and ccy != self.base:
                rate = self.fx.get(ccy)
                if not rate or at - rate["observed_at"] > self.max_age:
                    reason = "No fresh FX rate"
                elif needed * rate["ask"] <= self.cash[self.base]:
                    cost = needed * rate["ask"]
                    self.cash[self.base] -= cost
                    self.cash[ccy] += needed
                    self.log(at, "conversion", order_id=order["id"], from_currency=self.base,
                             to_currency=ccy, paid=cost, received=needed, rate=rate["ask"],
                             rate_observed_at=rate["observed_at"].isoformat(), rate_available_at=rate["at"].isoformat())
            if gross + fee > self.cash[ccy]:
                reason = reason or "Insufficient settled cash"
            if not reason:
                self.cash[ccy] -= gross + fee
                self.holdings[symbol] += qty
        if reason:
            self.log(at, "rejected", **details, reason=reason)
        else:
            settles = quote["settles_at"] if side == "sell" else at
            self.log(at, "fill", **details, fee=fee, settles_at=settles.isoformat())

    def snapshot(self, at):
        unsettled = defaultdict(Decimal)
        for items in self.receivables.values():
            for ccy, amount, _ in items:
                unsettled[ccy] += amount
        native_values = defaultdict(Decimal, self.cash)
        for ccy, amount in unsettled.items():
            native_values[ccy] += amount
        marks = {}
        for symbol, qty in self.holdings.items():
            if qty:
                quote = self.quotes[symbol]
                value = qty * quote["bid"]
                native_values[self.instruments[symbol]] += value
                marks[symbol] = dict(quantity=qty, currency=self.instruments[symbol],
                                     bid=quote["bid"], native_value=value, observed_at=quote["observed_at"].isoformat(),
                                     stale=at - quote["observed_at"] > self.max_age)
        total = Decimal(0)
        missing, stale_fx = [], []
        for ccy, amount in sorted(native_values.items()):
            if not amount:
                continue
            if ccy == self.base:
                total += amount
            elif ccy in self.fx:
                rate = self.fx[ccy]
                total += amount * rate["bid"]
                if at - rate["observed_at"] > self.max_age:
                    stale_fx.append(ccy)
            else:
                missing.append(ccy)
        return dict(at=at.isoformat(), settled_cash=dict(self.cash), unsettled_cash=dict(unsettled),
                    positions=marks, native_exposure=dict(native_values), equity=None if missing else total,
                    fx_bid={self.base: Decimal(1), **{ccy: row["bid"] for ccy, row in self.fx.items()}},
                    missing_fx=missing, stale_fx=stale_fx)


def replay_venues(plan):
    """Fixed-quantity orders attempt the first fresh quote observed strictly after submission."""
    account = VenueAccount(plan)
    tape = parse_tape(plan, account.base, account.instruments)
    batches = {at: list(rows) for at, rows in groupby(tape, key=lambda event: event[0])}
    clock = set(batches) | {row["settles_at"] for _, kind, _, row in tape if kind == "quotes"}
    pending = defaultdict(list)
    snapshots = []
    for at in sorted(clock):
        if at not in batches and at not in account.receivables:
            continue
        account.settle(at)
        opportunities = []
        for _, kind, key, row in batches.get(at, []):
            if kind == "orders":
                # Same-instant orders cannot participate in this quote.
                pending[row["symbol"]].append(row)
                account.log(at, "decision", order_id=key, symbol=row["symbol"], side=row["side"],
                            quantity=row["quantity"])
                continue
            book = account.fx if kind == "fx" else account.quotes
            latest = book.get(key)
            if latest and latest["observed_at"] > row["observed_at"]:
                account.log(at, "older_update_ignored", instrument=key, observed_at=row["observed_at"].isoformat())
                continue
            book[key] = row
            account.log(at, "fx" if kind == "fx" else "quote", instrument=key, bid=row["bid"], ask=row["ask"],
                        observed_at=row["observed_at"].isoformat())
            if kind == "quotes" and at - row["observed_at"] <= account.max_age:
                waiting = pending.pop(key, [])
                for order in waiting:
                    if order["at"] < row["observed_at"]:
                        opportunities.append((order, row))
                    else:
                        pending[key].append(order)
        for order, quote in sorted(opportunities, key=lambda pair: (pair[0]["at"], pair[0]["id"])):
            account.attempt(at, order, quote)
        # Sale proceeds with zero lag become spendable after all simultaneous attempts.
        account.settle(at)
        snapshots.append(account.snapshot(at))
    pending_ids = sorted(order["id"] for waiting in pending.values() for order in waiting)
    return {"base_currency": account.base, "timeline": account.events, "accounts": snapshots,
            "pending_order_ids": pending_ids}


def stress_snapshot(snapshot, base, spot_shocks, fx_shocks):
    """Joint relative shocks to marked instruments and base-per-native FX rates."""
    if not isinstance(spot_shocks, dict) or not isinstance(fx_shocks, dict):
        raise ValueError("Supply both shock maps as JSON objects.")
    if snapshot["equity"] is None:
        raise ValueError("Cannot stress an account with missing FX marks.")
    if set(spot_shocks) - snapshot["positions"].keys():
        raise ValueError("Choose instruments held at the selected timestamp.")
    if base in fx_shocks or set(fx_shocks) - snapshot["fx_bid"].keys():
        raise ValueError("Choose a marked foreign currency for each FX shock.")

    def factor(shocks, key):
        try:
            change = Decimal(str(shocks.get(key, 0)))
        except InvalidOperation as exc:
            raise ValueError("Use numeric relative shocks, for example -0.10.") from exc
        if not change.is_finite() or change < -1:
            raise ValueError("Relative shocks must be finite and at least -1.")
        return 1 + change

    rows = []
    def revalue(kind, key, ccy, amount, price_factor):
        if not amount:
            return
        value = amount * Decimal(snapshot["fx_bid"][ccy])
        stressed = value * price_factor * factor(fx_shocks, ccy)
        rows.append(dict(kind=kind, key=key, currency=ccy, base_value=str(value),
                         stressed_value=str(stressed), pnl=str(stressed - value)))

    for key, mark in snapshot["positions"].items():
        revalue("position", key, mark["currency"], Decimal(mark["native_value"]), factor(spot_shocks, key))
    for kind in ("settled_cash", "unsettled_cash"):
        for ccy, amount in snapshot[kind].items():
            revalue(kind, ccy, ccy, Decimal(amount), Decimal(1))
    delta = sum((Decimal(row["pnl"]) for row in rows), Decimal(0))
    return dict(at=snapshot["at"], base_currency=base, equity=str(snapshot["equity"]), pnl=str(delta),
                stressed_equity=str(Decimal(snapshot["equity"]) + delta), components=rows)


def venue_report(plan):
    """Return exact decimal money and quantity fields as JSON strings."""
    result = replay_venues(plan)
    if "stress" in plan:
        spec = plan["stress"]
        if not isinstance(spec, dict):
            raise ValueError("Supply stress as an object with a timestamp and optional shock maps.")
        cutoff = instant(spec["at"])
        snapshot = next((s for s in reversed(result["accounts"]) if instant(s["at"]) <= cutoff), None)
        if snapshot is None:
            raise ValueError("Stress time precedes the first event.")
        result["stress"] = stress_snapshot(snapshot, result["base_currency"], spec.get("spot", {}), spec.get("fx", {}))
    return json.loads(json.dumps(result, default=str))
