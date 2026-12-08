#include "workbench/variance.hpp"

#include <algorithm>
#include <limits>
#include <stdexcept>

namespace workbench {
void forecast_variance(const double* squared_returns, std::size_t count,
                       std::size_t lookback, double decay, double horizon,
                       double* persistence, double* ewma) {
    if (lookback < 2 || !(0.0 < decay && decay < 1.0) || !(horizon > 0.0))
        throw std::invalid_argument("Invalid variance forecast parameters");
    const double unavailable = std::numeric_limits<double>::quiet_NaN();
    std::fill_n(persistence, count, unavailable);
    std::fill_n(ewma, count, unavailable);
    long double sum = 0.0L;
    double variance = 0.0;
    for (std::size_t i = 1; i < count; ++i) {
        if (i > lookback) sum -= squared_returns[i - lookback];
        sum += squared_returns[i];
        if (i < lookback) continue;
        const double mean = static_cast<double>(sum / lookback);
        variance = i == lookback ? mean : decay * variance + (1.0 - decay) * squared_returns[i];
        persistence[i] = horizon * mean;
        ewma[i] = horizon * variance;
    }
}
}  // namespace workbench
