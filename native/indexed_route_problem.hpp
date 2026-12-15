#pragma once

#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <optional>
#include <stdexcept>
#include <string>
#include <tuple>
#include <utility>
#include <vector>

namespace courier {
using Amount = std::int64_t;
using Clock = std::chrono::steady_clock;
using JumpMatrix = std::vector<std::vector<int>>;
// One-based task numbers. Positive picks up (or visits a waypoint), negative delivers.
using VisitSequence = std::vector<int>;
using RewardSearchResult = std::tuple<bool, Amount, std::optional<VisitSequence>, std::uint64_t>;
using InfeasibleSelections = std::vector<std::vector<int>>;
using ExactSearchResult = std::tuple<RewardSearchResult, InfeasibleSelections, std::string>;
using CollateralBound = std::pair<Amount, std::vector<int>>;
using RouteRefinement = std::pair<bool, std::optional<VisitSequence>>;
using TaskRow = std::array<Amount, 8>;

struct SearchTimeout {};

enum class TaskKind : std::uint8_t { Optional, Accepted, Aboard, Waypoint };

struct RouteTask {
    int pickup, delivery;
    Amount volume, collateral, reward;
    // Delivery time is relative to acceptance for contracts taken at pickup.
    Amount latestPickup, deliveryLimit;
    TaskKind kind;
};

struct IndexedRouteProblem {
    JumpMatrix distance;
    int finishSystem, horizonSeconds, secondsPerJump, serviceSeconds, parcelLimit;
    Amount cargoCapacity, collateralBudget;
    bool rollingCollateral;
    std::vector<RouteTask> tasks;
    int mandatoryCount = 0, mandatoryServices = 0;
    Amount committedReward = 0, reservedCollateral = 0, initialLoad = 0;
    int initialParcelCount = 0;
    bool hasRelativeDeadlines = false, symmetric = true;

    IndexedRouteProblem(JumpMatrix matrix, const std::vector<TaskRow>& rows, int finishSystem,
                        int horizonSeconds, int secondsPerJump, int serviceSeconds, int parcelLimit,
                        Amount cargoCapacity, Amount collateralBudget, bool rollingCollateral);

    // Every optional contract requires a pickup and a delivery. A negative
    // budget means service alone already exceeds the planning horizon.
    int jumpBudget(int taskCount) const {
        Amount services = mandatoryServices + 2LL * (taskCount - mandatoryCount);
        Amount remaining = horizonSeconds - services * serviceSeconds;
        return remaining < 0 ? -1 : int(remaining / secondsPerJump);
    }

    int jumpsToFinish(int system) const {
        return finishSystem < 0 ? 0 : distance[system][finishSystem];
    }
    bool requiresAcceptanceAtPickup(const RouteTask& job) const {
        return rollingCollateral && job.kind == TaskKind::Optional;
    }

    std::optional<RewardSearchResult> solveSingleLane(Amount rewardFloor, double seconds) const;
    std::optional<CollateralBound> computeCollateralBound(double seconds) const;
    // CP-SAT reports objectives as doubles. Both the scheduler and the
    // optional module use this check before reserving time or building a model.
    std::string tripFlowSkipReason() const {
        if (distance.size() > 256) return "system limit";
        if (tasks.size() > 1024) return "task limit";
        if (totalReward() >= (Amount{1} << 53)) return "objective precision";
        return {};
    }
    Amount totalReward() const {
        Amount total = 0;
        for (const auto& job : tasks)
            total += job.reward;
        return total;
    }
    ExactSearchResult maximizeReward(Amount rewardFloor, double seconds, int workers = 1) const;
    RouteRefinement minimizeManifestJumps(const std::vector<int>& selected, int jumps,
                                          double seconds) const;
    std::optional<VisitSequence> buildInitialRoute(const std::vector<int>& ranked,
                                                   double seconds) const;
    std::optional<VisitSequence> improveRoute(const VisitSequence& seed,
                                              const std::vector<int>& preferred, Amount ceiling,
                                              unsigned randomSeed, double seconds) const;
};

inline Clock::time_point searchDeadline(double seconds) {
    if (!(seconds >= 0 && seconds <= 86400)) throw std::invalid_argument("invalid search time");
    return Clock::now() +
           std::chrono::duration_cast<Clock::duration>(std::chrono::duration<double>(seconds));
}
} // namespace courier
