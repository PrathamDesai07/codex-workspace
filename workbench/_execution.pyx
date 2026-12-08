"""CPython bindings to the shared C++ execution and cost-basis calculations."""
cdef extern from "workbench/execution.hpp" namespace "workbench":
    cdef cppclass OrderSize:
        bint buy
        double reference, price, requested, executable
    cdef cppclass AccountFill:
        double quantity, fee, slippage, cash_after, shares_after
    cdef cppclass CostBasis:
        double average, realized
    OrderSize size_daily(double, double, double, double, double, double, double)
    OrderSize size_portfolio(double, double, double, double, double, double)
    AccountFill book_fill(double, double, const OrderSize&, double, double)
    CostBasis update_basis(double, double, const OrderSize&, const AccountFill&)


def daily_size(double cash, double shares, double reference, double target,
               double fee_rate, double slippage_rate, volume_limit):
    cdef OrderSize result = size_daily(cash, shares, reference, target, fee_rate,
                                       slippage_rate, -1.0 if volume_limit is None else volume_limit)
    return bool(result.buy), result.price, result.requested, result.executable


def portfolio_size(double equity, double shares, double reference, double target,
                   double slippage_rate, volume_limit):
    cdef OrderSize result = size_portfolio(equity, shares, reference, target, slippage_rate,
                                           -1.0 if volume_limit is None else volume_limit)
    return bool(result.buy), result.price, result.requested, result.executable


def fill(double cash, double shares, bint buy, double reference, double price,
         double quantity, double fee_rate, average_cost=None):
    cdef OrderSize order
    order.buy = buy
    order.reference = reference
    order.price = price
    cdef AccountFill result = book_fill(cash, shares, order, quantity, fee_rate)
    cdef CostBasis basis
    average = realized = None
    if average_cost is not None and result.quantity > 0:
        basis = update_basis(average_cost, shares, order, result)
        average = basis.average
        realized = None if buy else basis.realized
    return (result.quantity, result.fee, result.slippage, result.cash_after,
            result.shares_after, average, realized)


cdef extern from "workbench/variance.hpp" namespace "workbench":
    void forecast_variance(const double*, size_t, size_t, double, double, double*, double*) except +


def variance_forecasts(const double[::1] squared, size_t lookback, double decay, double horizon):
    import numpy as np
    persistence = np.empty(squared.shape[0], dtype=np.float64)
    ewma = np.empty_like(persistence)
    cdef double[::1] trailing = persistence
    cdef double[::1] smoothed = ewma
    if squared.shape[0]:
        forecast_variance(&squared[0], squared.shape[0], lookback, decay, horizon,
                          &trailing[0], &smoothed[0])
    return persistence, ewma
