#pragma once

#include "indexed_route_problem.hpp"
#include <variant>

namespace courier {
// Eligibility depends on the problem and (for itineraries) the verified floor.
// Timeouts and index exhaustion are execution outcomes, never proof of infeasibility.
struct Lane {
    int pickup, delivery;
};
std::optional<Lane> singleLane(const IndexedRouteProblem& problem);

struct WalletTable {
    Amount unit;
    int capacity;
};
std::optional<WalletTable> walletTable(const IndexedRouteProblem& problem);

struct ItineraryBudget {
    int legs, jumps;
};
struct Skip {
    const char* reason;
};
std::variant<ItineraryBudget, Skip> itineraryBudget(const IndexedRouteProblem& problem,
                                                    Amount rewardFloor);

// Both native modules check this before reserving time or building a model.
// CP-SAT reports objectives as doubles.
inline std::optional<Skip> tripFlowExclusion(const IndexedRouteProblem& problem) {
    if (problem.distance.size() > 256) {
        return Skip{"system limit"};
    }
    if (problem.tasks.size() > 1024) {
        return Skip{"task limit"};
    }
    if (problem.totalReward() >= (Amount{1} << 53)) {
        return Skip{"objective precision"};
    }
    return std::nullopt;
}
} // namespace courier
