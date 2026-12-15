#include "problem.hpp"
#include <numeric>

namespace courier {
// A locked wallet gives a 0/1 knapsack relaxation. Its value is a ceiling.
// The selected jobs still need a real itinerary before they earn any ISK.
std::optional<Selection> Problem::collateralBound(double seconds) const {
    if (rolling || mandatory == int(jobs.size())) return std::nullopt;
    auto end = deadline(seconds);
    Amount funds = budget - reserved;
    Amount unit = 0, left = funds;
    for (int i = mandatory; i < int(jobs.size()); ++i) {
        unit = std::gcd(unit, jobs[i].collateral);
        if (left >= 0) left -= jobs[i].collateral;
    }
    if (left >= 0) return std::nullopt; // All jobs fit the wallet.
    // Normalize exact currency units. Decline large tables without rounding.
    constexpr int maxCells = 2'000'000;
    int count = int(jobs.size()) - mandatory;
    if (funds / unit >= maxCells / count) return std::nullopt;
    int capacity = int(funds / unit);
    std::vector<Amount> value(capacity + 1, committed);
    std::vector<bool> take(std::size_t(count) * (capacity + 1));
    for (int i = 0; i < count; ++i) {
        if (Clock::now() >= end) return std::nullopt;
        const auto& job = jobs[mandatory + i];
        Amount cost = job.collateral / unit;
        for (int b = capacity; b >= cost; --b) {
            Amount included = value[b - cost] + job.reward;
            if (included > value[b]) {
                value[b] = included;
                take[i * (capacity + 1) + b] = true;
            }
        }
    }
    std::vector<int> selected;
    int balance = capacity;
    for (int i = count - 1; i >= 0; --i) {
        if (take[i * (capacity + 1) + balance]) {
            selected.push_back(mandatory + i);
            balance -= int(jobs[mandatory + i].collateral / unit);
        }
    }
    return Selection{value[capacity], selected};
}
} // namespace courier
