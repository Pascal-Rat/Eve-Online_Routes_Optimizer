#include "indexed_route_problem.hpp"
#include <utility>

namespace courier {
IndexedRouteProblem::IndexedRouteProblem(JumpMatrix matrix, const std::vector<TaskRow>& rows,
                                         int finishSystem, int horizonSeconds, int secondsPerJump,
                                         int serviceSeconds, int parcelLimit, Amount cargoCapacity,
                                         Amount collateralBudget, bool rollingCollateral)
    : distance(std::move(matrix)), finishSystem(finishSystem), horizonSeconds(horizonSeconds),
      secondsPerJump(secondsPerJump), serviceSeconds(serviceSeconds), parcelLimit(parcelLimit),
      cargoCapacity(cargoCapacity), collateralBudget(collateralBudget),
      rollingCollateral(rollingCollateral) {
    // Limit dimensions and all intermediate sums before entering the unchecked inner loops.
    if (distance.empty() || distance.size() > 65535 || rows.size() > 65535 || finishSystem < -1 ||
        finishSystem >= int(distance.size()) || horizonSeconds < 0 || secondsPerJump <= 0 ||
        serviceSeconds < 0 || parcelLimit < 0 || cargoCapacity < 0 || collateralBudget < 0) {
        throw std::invalid_argument("unsupported route dimensions");
    }
    const int n = int(distance.size());
    for (const auto& row : distance) {
        if (int(row.size()) != n) {
            throw std::invalid_argument("incomplete jump matrix");
        }
    }
    for (int i = 0; i < n; ++i) {
        for (int j = 0; j < n; ++j) {
            int value = distance[i][j];
            if (value != distance[j][i]) {
                symmetric = false;
            }
            if (value < 0 || value > 1000000 || (i == j && value)) {
                throw std::invalid_argument("invalid jump metric");
            }
        }
    }
    // Projecting a trip onto a subset of its jobs must never lengthen travel.
    for (const auto& row : distance) {
        for (int k = 0; k < n; ++k) {
            for (int j = 0; j < n; ++j) {
                if (row[j] > row[k] + distance[k][j]) {
                    throw std::invalid_argument("jump matrix violates triangle inequality");
                }
            }
        }
    }

    Amount rewardHeadroom = Amount{1} << 62;
    Amount previousReward = rewardHeadroom;
    for (const auto& [pickup, delivery, volume, collateral, reward, latestPickup, deliveryLimit,
                      taskKind] : rows) {
        if (pickup < 0 || pickup >= n || delivery < 0 || delivery >= n || volume < 0 ||
            collateral < 0 || reward < 0 || reward > rewardHeadroom || taskKind < 0 ||
            taskKind > 3 || latestPickup > horizonSeconds || deliveryLimit > horizonSeconds) {
            throw std::invalid_argument("invalid courier job");
        }
        rewardHeadroom -= reward;
        auto kind = TaskKind(taskKind);
        if (kind == TaskKind::Optional) {
            if (reward > previousReward) {
                throw std::invalid_argument("unsorted optional jobs");
            }
            previousReward = reward;
            if (rollingCollateral && deliveryLimit < horizonSeconds) {
                hasRelativeDeadlines = true;
            }
        } else {
            if (mandatoryCount != int(tasks.size()) ||
                collateral > collateralBudget - reservedCollateral) {
                throw std::invalid_argument("invalid commitments");
            }
            if (kind == TaskKind::Waypoint &&
                (pickup != delivery || volume || collateral || reward)) {
                throw std::invalid_argument("invalid waypoint");
            }
            if (kind == TaskKind::Aboard) {
                if (volume > cargoCapacity - initialLoad || ++initialParcelCount > parcelLimit) {
                    throw std::invalid_argument("invalid initial cargo");
                }
                initialLoad += volume;
            }
            reservedCollateral += collateral;
            committedReward += reward;
            ++mandatoryCount;
            if (kind != TaskKind::Waypoint) {
                mandatoryServices += kind == TaskKind::Aboard ? 1 : 2;
            }
        }
        tasks.push_back({int(pickup), int(delivery), volume, collateral, reward, latestPickup,
                         deliveryLimit, kind});
    }
}
} // namespace courier
