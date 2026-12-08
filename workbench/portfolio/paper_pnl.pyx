"""Attribute paper minus simulated execution P&L on a common terminal mark."""

from workbench._frame cimport set_column

from math import isfinite

import pandas as pd

from workbench.portfolio.paper import KEY, reconcile


def paper_pnl_bridge(bundle, records, ending_equity=None):
    paired = reconcile(bundle.result, records)
    if ending_equity is not None and not isfinite(ending_equity):
        raise ValueError("Paper ending equity must be finite.")
    orders = bundle.result.orders
    fills = bundle.result.fills.set_index("order_id")
    sim_fees = orders.assign(fee=orders.id.map(fills.fee).fillna(0)).set_index(KEY).fee
    paper_fees = {}
    if "fee" in records:
        amounts = records[KEY + ["fee"]].replace("", None).dropna(subset=["fee"]).copy()
        set_column(amounts, "signal_date", pd.to_datetime(amounts.signal_date))
        set_column(amounts, "fee", pd.to_numeric(amounts.fee))
        if not amounts.fee.map(isfinite).all():
            raise ValueError("Paper fees must be finite in account currency.")
        paper_fees = amounts.set_index(KEY).fee.to_dict()

    end = bundle.result.equity.date.iloc[-1]
    marks = bundle.bars.groupby("symbol").tail(1).set_index("symbol")
    opens = bundle.bars.set_index(["date", "symbol"]).open
    components = dict(quantity_and_side=0., timing=0., execution_price=0., unmatched_fills=0.,
                      fills_without_reference=0., fees_known=0.)
    rows = []
    unknown = []
    for row in paired.itertuples(index=False):
        key = (row.signal_date, row.symbol)
        detail = dict(signal_date=row.signal_date.date().isoformat(), symbol=row.symbol, difference=row.difference)
        def signed(side, qty):
            return 0. if pd.isna(qty) or not qty else float(qty) * (1 if side == "Buy" else -1)
        qs = signed(row.side_sim, row.filled_quantity_sim)
        qp = signed(row.side_paper, row.filled_quantity_paper)
        if qp and row.execution_date_paper > end:
            raise ValueError("Paper executions must fall within the simulation window.")
        if qp and row.execution_date_paper < bundle.result.equity.date.iloc[0]:
            raise ValueError("Paper executions must fall within the simulation window.")
        fee_known = not qp or key in paper_fees
        fees = float(sim_fees.get(key, 0.) - paper_fees.get(key, 0.))
        components["fees_known"] += fees
        detail.update(fees_known=fees, paper_fee_known=fee_known)
        if not fee_known:
            unknown.append("Missing paper fee")
        if (qp or qs) and row.symbol not in marks.index:
            unknown.append("Missing terminal mark")
            rows.append(dict(detail, attribution="Missing terminal mark"))
            continue
        if qp or qs:
            mark = float(marks.at[row.symbol, "close"])
            detail.update(mark=mark, marked_on=marks.at[row.symbol, "date"].date().isoformat())
            if qs and qp:
                rs = float(opens.at[(row.execution_date_sim, row.symbol)])
                rp = opens.get((row.execution_date_paper, row.symbol))
                if pd.isna(rp):
                    # Gross difference remains observable even when its timing split is unavailable.
                    total = qp * (mark - row.fill_price_paper) - qs * (mark - row.fill_price_sim)
                    detail.update(fills_without_reference=total, attribution="Missing paper session open")
                else:
                    detail.update(quantity_and_side=(qp - qs) * (mark - rs), timing=qp * (rs - rp),
                                  execution_price=qs * (row.fill_price_sim - rs) - qp * (row.fill_price_paper - rp))
            else:
                delta = qp * (mark - row.fill_price_paper) if qp else -qs * (mark - row.fill_price_sim)
                detail.update(unmatched_fills=delta)
        for field in ("quantity_and_side", "timing", "execution_price", "unmatched_fills", "fills_without_reference"):
            components[field] += float(detail.get(field, 0.))
        rows.append(detail)
    explained = sum(components.values())
    observed = None if ending_equity is None else float(ending_equity - bundle.result.equity.equity.iloc[-1])
    return dict(currency=bundle.settings.currency, end=end.date().isoformat(), components=components,
                explained_from_available_records=explained, observed_equity_gap=observed,
                unexplained=None if observed is None else observed - explained,
                missing_inputs=sorted(set(unknown)), rows=rows)
