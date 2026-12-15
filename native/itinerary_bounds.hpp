#pragma once

#include "crossing_lower_bound.hpp"
#include <memory>

namespace courier::itinerary {
using Mask = std::uint64_t;
constexpr int maxLegs = 31; // One bit per visit, including the starting system.
constexpr int maxTasks = 64;
// Every job can introduce two ports besides the depot. Only the optional
// enumeration of graph partitions needs a small map.
constexpr int maxSystems = 2 * maxTasks + 1;
static_assert(maxSystems <= 256); // Half paths store system indices in one byte.
constexpr int maxCuts = WeightedPartition::maxSystems;
static_assert(2 * maxCuts <= maxLegs);
constexpr Amount scale = 64; // Fractional cargo prices, with integer proof arithmetic.
using Crossings = std::array<std::uint8_t, maxCuts>;

// A nonnegative price per cargo unit on each leg, plus a price per job.
// Pay for all available capacity, then add each job's best positive net
// reward. This overestimates every feasible schedule at *any* prices.
struct CapacityPrices {
    std::array<Amount, maxLegs> cargo{};
    Amount service = 0;

    bool adjust(std::span<Amount> excess, int extraJobs, Amount capacity, Amount gap);
};

// Summing the contributions of many subsets is the hot loop at the join.
// A byte table keeps the cost independent of the number of set bits.
struct SubsetSums {
    Amount sums[maxTasks / 8][256] = {};
    void build(std::span<const Amount> weights) {
        for (int i = 0; i < int(weights.size()); ++i) {
            int bit = 1 << (i % 8);
            for (int j = 0; j < bit; ++j) {
                sums[i / 8][bit + j] = sums[i / 8][j] + weights[i];
            }
        }
    }
    Amount operator()(Mask bits) const {
        Amount total = 0;
        for (const auto& row : sums) {
            total += row[bits & 255];
            bits >>= 8;
        }
        return total;
    }
};

struct TripProfile {
    int jumps;
    Crossings crossings;
    auto operator<=>(const TripProfile&) const = default;
};
struct TripBound {
    Amount ceiling, legAllowance;
    int jobLimit;
    SubsetSums missing, aboard;
};

std::unique_ptr<TripBound> boundTrips(const IndexedRouteProblem& problem,
                                      std::span<const WeightedPartition> cuts,
                                      const TripProfile& profile, Amount floor);
} // namespace courier::itinerary
