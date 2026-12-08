#pragma once

#include <cstddef>

namespace workbench {
// One row per close. squared_returns[0] is the unavailable first return.
// Both outputs are integrated variance over the requested number of sessions.
void forecast_variance(const double* squared_returns, std::size_t count,
                       std::size_t lookback, double decay, double horizon,
                       double* persistence, double* ewma);
}  // namespace workbench
