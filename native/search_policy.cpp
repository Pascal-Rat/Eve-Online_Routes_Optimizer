#include "search_policy.hpp"
#include "itinerary_bounds.hpp"
#include <limits>
#include <numeric>

namespace courier {
std::optional<Lane> singleLane(const IndexedRouteProblem& p) {
    if (p.rollingCollateral || p.mandatoryCount || !p.symmetric || p.tasks.empty() ||
        p.tasks.size() > 1024 || Amount(p.jumpsToFinish(0)) * p.secondsPerJump > p.horizonSeconds)
        return std::nullopt;
    const auto& first = p.tasks.front();
    if (p.distance[first.pickup][first.delivery] == 0) return std::nullopt;
    for (const auto& job : p.tasks)
        if (job.pickup != first.pickup || job.delivery != first.delivery ||
            job.deliveryLimit < p.horizonSeconds || job.latestPickup < p.horizonSeconds)
            return std::nullopt;
    return Lane{first.pickup, first.delivery};
}

std::optional<WalletTable> walletTable(const IndexedRouteProblem& p) {
    const int count = int(p.tasks.size()) - p.mandatoryCount;
    if (p.rollingCollateral || count == 0) return std::nullopt;
    Amount available = p.collateralBudget - p.reservedCollateral;
    Amount unit = 0, unused = available;
    for (int i = p.mandatoryCount; i < int(p.tasks.size()); ++i) {
        unit = std::gcd(unit, p.tasks[i].collateral);
        if (unused >= 0) unused -= p.tasks[i].collateral;
    }
    // Normalize exact currency units. Decline large tables without rounding.
    constexpr int maxCells = 2'000'000;
    if (unused >= 0 || available < 0 || !unit || available / unit >= maxCells / count)
        return std::nullopt;
    return WalletTable{unit, int(available / unit)};
}

std::variant<ItineraryBudget, Skip> itineraryBudget(const IndexedRouteProblem& problem,
                                                    Amount rewardFloor) {
    using namespace itinerary;
    if (rewardFloor < 0) return Skip{"no incumbent"};
    if (!problem.rollingCollateral) return Skip{"locked collateral"};
    if (problem.finishSystem != 0) return Skip{"not a round trip"};
    if (!problem.symmetric) return Skip{"asymmetric distances"};
    if (problem.mandatoryCount) return Skip{"mandatory stops"};
    if (problem.tasks.size() > maxTasks) return Skip{"task mask"};
    if (problem.distance.size() > maxSystems) return Skip{"system index"};
    // Jobs are sorted by reward. Even taking the most lucrative first,
    // a winning route needs this much service time before it can travel.
    int minimumJobs = 0;
    Amount total = 0;
    for (const auto& job : problem.tasks) {
        if (job.pickup == job.delivery) return Skip{"local delivery"};
        if (job.latestPickup < problem.horizonSeconds || job.deliveryLimit < problem.horizonSeconds)
            return Skip{"time windows"};
        if (job.volume > problem.cargoCapacity) return Skip{"oversize cargo"};
        if (total <= rewardFloor) ++minimumJobs;
        total += job.reward;
    }
    // Leave headroom for fixed-point prices and the sum of all load gradients.
    if (total <= rewardFloor) return Skip{"total reward reached"};
    if (total > (Amount{1} << 54) / scale || problem.cargoCapacity > (Amount{1} << 48))
        return Skip{"price precision"};
    int shortest = std::numeric_limits<int>::max();
    for (int i = 0; i < int(problem.distance.size()); ++i)
        for (int j = 0; j < i; ++j)
            shortest = std::min(shortest, problem.distance[i][j]);
    if (!shortest) return Skip{"zero distance"};
    int jumps = problem.jumpBudget(minimumJobs);
    int legs = jumps / shortest;
    // Use visits when any improvement needs more contracts than travel legs.
    if (legs < 2 || legs > maxLegs) return Skip{"leg count"};
    if (legs >= minimumJobs) return Skip{"sparse trip"};
    return ItineraryBudget{legs, jumps};
}
} // namespace courier
