#pragma once

namespace workbench {

struct OrderSize {
    bool buy;
    double reference;
    double price;
    double requested;
    double executable;
};

struct AccountFill {
    double quantity;
    double fee;
    double slippage;
    double cash_after;
    double shares_after;
};

struct CostBasis {
    double average;
    double realized;
};

// A negative volume limit denotes unlimited participation. The caller supplies
// volume observed on the signal bar, including when execution is delayed.
OrderSize size_daily(double cash, double shares, double reference, double target,
                     double fee_rate, double slippage_rate, double volume_limit);

OrderSize size_portfolio(double opening_equity, double shares, double reference,
                         double target, double slippage_rate, double volume_limit);

AccountFill book_fill(double cash, double shares, const OrderSize& order,
                      double quantity, double fee_rate);

CostBasis update_basis(double average, double previous_shares,
                       const OrderSize& order, const AccountFill& fill);

}  // namespace workbench
