#pragma once

#include "itinerary_bounds.hpp"
#include <map>

namespace courier::itinerary {
constexpr int halfLength = (maxLegs + 1) / 2;
constexpr std::size_t indexBudget = std::size_t{64} * 1024 * 1024;

struct Endpoints {
    Mask pickup[maxSystems] = {}, delivery[maxSystems] = {}, all = 0;
    explicit Endpoints(const IndexedRouteProblem& problem) {
        for (int i = 0; i < int(problem.tasks.size()); ++i) {
            Mask bit = Mask{1} << i;
            const auto& job = problem.tasks[i];
            pickup[job.pickup] |= bit;
            delivery[job.delivery] |= bit;
            all |= bit;
        }
    }
};

// Read the outward path from the start, the return path backwards from
// the finish. A job can be served entirely in one half, or span the join.
struct ReachableJobs {
    Mask seen = 0, served = 0;
    void visit(Mask origins, Mask destinations) {
        served |= seen & destinations;
        seen |= origins;
    }
};
struct HalfPath {
    std::uint8_t system[halfLength + 1];
    ReachableJobs forward, backward;
    Mask before[halfLength], after[halfLength];
};
struct HalfKey {
    int system, legs, jumps;
    Crossings crossings;
    auto operator<=>(const HalfKey&) const = default;
};
using Groups = std::map<HalfKey, std::vector<HalfPath>>;

inline Crossings add(Crossings counts, const Crossings& more) {
    for (int i = 0; i < maxCuts; ++i) {
        counts[i] += more[i];
    }
    return counts;
}

bool enumerateHalves(Groups& groups, const IndexedRouteProblem& problem, const Endpoints& jobs,
                     std::span<const WeightedPartition> cuts, int legs, int jumps,
                     Clock::time_point deadline);
} // namespace courier::itinerary
