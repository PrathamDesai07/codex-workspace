#include "workbench/execution.hpp"

#include <algorithm>
#include <cmath>

namespace workbench {
namespace {
OrderSize make_order(double gap, double reference, double slippage_rate) {
    const bool buy = gap > 0.0;
    return {buy, reference, reference * (1.0 + (buy ? slippage_rate : -slippage_rate)), 0.0, 0.0};
}

void apply_limit(OrderSize& order, double requested, double limit) {
    order.requested = requested;
    order.executable = limit < 0.0 ? requested : std::min(requested, limit);
}
}  // namespace

OrderSize size_daily(double cash, double shares, double reference, double target,
                     double fee_rate, double slippage_rate, double volume_limit) {
    const double held_value = shares * reference;
    const double gap = target * (cash + held_value) - held_value;
    auto order = make_order(gap, reference, slippage_rate);
    if (std::abs(gap) <= 1e-10) return order;

    const double unit_cost = std::abs(order.price - reference) + order.price * fee_rate;
    const double denominator = reference + (order.buy ? target : -target) * unit_cost;
    const double available = order.buy ? cash / (order.price * (1.0 + fee_rate)) : shares;
    apply_limit(order, std::min(std::abs(gap / denominator), available), volume_limit);
    return order;
}

OrderSize size_portfolio(double opening_equity, double shares, double reference,
                         double target, double slippage_rate, double volume_limit) {
    const double gap = target * opening_equity - shares * reference;
    auto order = make_order(gap, reference, slippage_rate);
    if (std::abs(gap) <= 1e-10) return order;
    double requested = std::abs(gap) / reference;
    if (!order.buy) requested = target == 0.0 ? shares : std::min(shares, requested);
    apply_limit(order, requested, volume_limit);
    return order;
}

AccountFill book_fill(double cash, double shares, const OrderSize& order,
                      double quantity, double fee_rate) {
    if (order.buy) quantity = std::min(quantity, cash / (order.price * (1.0 + fee_rate)));
    const double change = order.buy ? quantity : -quantity;
    const double fee = quantity * order.price * fee_rate;
    return {quantity, fee, quantity * std::abs(order.price - order.reference),
            std::max(0.0, cash - change * order.price - fee), std::max(0.0, shares + change)};
}

CostBasis update_basis(double average, double previous_shares,
                       const OrderSize& order, const AccountFill& fill) {
    if (order.buy) {
        return {(average * previous_shares + fill.quantity * order.price + fill.fee) /
                    fill.shares_after, 0.0};
    }
    return {fill.shares_after == 0.0 ? 0.0 : average,
            fill.quantity * (order.price - average) - fill.fee};
}
}  // namespace workbench
