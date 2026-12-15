#include "trip_flow_model.hpp"
#include <numeric>
#include <set>

namespace courier {
namespace {
// Removing other parcels and flying directly only helps. Both pickup orders,
// each with three delivery orders, exhaust the possibilities for two jobs.
bool canHaulBoth(const IndexedRouteProblem& problem, const RouteTask& a, const RouteTask& b) {
    if (!problem.rollingCollateral &&
        (a.collateral > problem.collateralBudget - problem.reservedCollateral ||
         b.collateral > problem.collateralBudget - problem.reservedCollateral - a.collateral)) {
        return false;
    }
    bool together =
        problem.parcelLimit >= 2 && a.volume <= problem.cargoCapacity - b.volume &&
        (!problem.rollingCollateral || a.collateral <= problem.collateralBudget - b.collateral);
    auto canSchedulePair = [&](const RouteTask& first, const RouteTask& second, int deliveryOrder) {
        auto arrival = [&](int from, int to, Amount time) {
            return time + Amount(problem.distance[from][to]) * problem.secondsPerJump;
        };
        Amount start = arrival(0, first.pickup, 0);
        if (start > first.latestPickup) {
            return false;
        }
        int here = first.pickup;
        Amount time = start + problem.serviceSeconds;
        auto deliver = [&](const RouteTask& job, Amount pickup) {
            time = arrival(here, job.delivery, time) + problem.serviceSeconds;
            here = job.delivery;
            return time <= job.deliveryLimit + (problem.rollingCollateral ? pickup : 0);
        };
        if (deliveryOrder == 0 && !deliver(first, start)) {
            return false;
        }
        Amount next = arrival(here, second.pickup, time);
        if (next > second.latestPickup) {
            return false;
        }
        here = second.pickup;
        time = next + problem.serviceSeconds;
        if (deliveryOrder == 1 && !deliver(first, start)) {
            return false;
        }
        if (!deliver(second, next)) {
            return false;
        }
        if (deliveryOrder == 2 && !deliver(first, start)) {
            return false;
        }
        return time + Amount(problem.jumpsToFinish(here)) * problem.secondsPerJump <=
               problem.horizonSeconds;
    };
    for (int deliveryOrder = 0; deliveryOrder < (together ? 3 : 1); ++deliveryOrder) {
        if (canSchedulePair(a, b, deliveryOrder) || canSchedulePair(b, a, deliveryOrder)) {
            return true;
        }
    }
    return false;
}
} // namespace

void TripFlowModel::addContractConflicts(TripFlowBound& result) {
    int n = int(problem.tasks.size());
    std::vector<std::vector<bool>> adjacent(n, std::vector<bool>(n));
    std::vector<int> degree(n);
    for (int i = problem.mandatoryCount; i < n; ++i) {
        if (Clock::now() >= deadline) {
            return;
        }
        for (int j = i + 1; j < n; ++j) {
            if (canHaulBoth(problem, problem.tasks[i], problem.tasks[j])) {
                continue;
            }
            adjacent[i][j] = adjacent[j][i] = true;
            ++degree[i];
            ++degree[j];
            ++result.pairs;
        }
    }
    if (!result.pairs) {
        return;
    }
    std::vector<int> priority(n - problem.mandatoryCount);
    std::iota(priority.begin(), priority.end(), problem.mandatoryCount);
    std::stable_sort(priority.begin(), priority.end(),
                     [&](int a, int b) { return degree[a] > degree[b]; });
    // Cover incompatible pairs by at-most-one constraints. Uncovered edges
    // are still useful even when they belong to no larger clique.
    std::set<std::vector<int>> cliques;
    for (int i : priority) {
        if (Clock::now() >= deadline) {
            return;
        }
        std::vector<int> group{i};
        for (int j : priority) {
            if (std::all_of(group.begin(), group.end(), [&](int k) { return adjacent[j][k]; })) {
                group.push_back(j);
            }
        }
        if (group.size() > 2) {
            std::sort(group.begin(), group.end());
            cliques.insert(std::move(group));
        }
    }
    for (const auto& group : cliques) {
        std::vector<sat::BoolVar> choices;
        for (int i : group) {
            choices.push_back(selected[i]);
            for (int j : group) {
                adjacent[i][j] = false;
            }
        }
        model.AddAtMostOne(choices);
        ++result.cliques;
    }
    for (int i = problem.mandatoryCount; i < n; ++i) {
        for (int j = i + 1; j < n; ++j) {
            if (adjacent[i][j]) {
                model.AddAtMostOne({selected[i], selected[j]});
            }
        }
    }
}
} // namespace courier
