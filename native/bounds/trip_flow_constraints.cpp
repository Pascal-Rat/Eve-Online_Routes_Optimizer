#include "trip_flow_model.hpp"
#include <set>
#include <bit>

namespace courier {
namespace {
struct TripArc {
    int from, to;
    sat::IntVar count;
};

// A route has at most two service stops per job plus a terminal leg.
// Split a leg at intermediate systems lying on a shortest path. Each
// original leg uses any resulting directed arc at most once.
bool hasIntermediateStop(const JumpMatrix& distance, int from, int to) {
    for (int k = 0; k < int(distance.size()); ++k) {
        if (distance[from][k] && distance[k][to] &&
            distance[from][k] + distance[k][to] == distance[from][to]) {
            return true;
        }
    }
    return false;
}

void addCapacityConstraints(TripFlowModel& flow, const std::vector<int>& tasks,
                            const sat::LinearExpr& trips, bool collateral) {
    const auto& problem = flow.problem;
    Amount capacity = collateral ? problem.collateralBudget : problem.cargoCapacity;
    // Keep the entire linear expression within CP-SAT's integer range.
    Amount systems = problem.distance.size();
    Amount possibleLegs = systems * systems * (2 * Amount(problem.tasks.size()) + 1);
    if (capacity > (Amount{1} << 62) / (possibleLegs + int(problem.tasks.size()))) {
        return;
    }
    sat::LinearExpr total, large[3];
    for (int i : tasks) {
        const auto& job = problem.tasks[i];
        Amount value = collateral ? job.collateral : job.volume;
        if (value > capacity) {
            flow.model.AddEquality(flow.selected[i], 0);
            continue;
        }
        total += value * flow.selected[i];
        for (int k = 1; k <= 3; ++k) {
            if (value > capacity / (k + 1)) {
                large[k - 1] += flow.selected[i];
            }
        }
    }
    flow.model.AddLessOrEqual(total, capacity * trips);
    for (int k = 1; k <= 3; ++k) {
        flow.model.AddLessOrEqual(large[k - 1], k * trips);
    }
}
} // namespace

// Count repeated trips explicitly. For each partition, all shipments whose
// endpoints are on opposite sides have to cross in their delivery direction.
void TripFlowModel::addTripConstraints() {
    int n = int(problem.distance.size());
    std::vector<TripArc> legs;
    std::vector<sat::LinearExpr> balance(n);
    sat::LinearExpr elapsed = serviceSeconds;
    for (int u = 0; u < n; ++u) {
        if (Clock::now() >= deadline) {
            return;
        }
        for (int v = 0; v < n; ++v) {
            if (u == v || hasIntermediateStop(problem.distance, u, v)) {
                continue;
            }
            Amount cost = Amount(problem.distance[u][v]) * problem.secondsPerJump;
            int limit = 2 * int(problem.tasks.size()) + 1;
            if (cost) {
                limit = std::min(limit, int(problem.horizonSeconds / cost));
            }
            if (!limit) {
                continue;
            }
            auto trips = model.NewIntVar(operations_research::Domain(0, limit));
            legs.push_back({u, v, trips});
            balance[u] += trips;
            balance[v] -= trips;
            elapsed += cost * trips;
        }
    }
    model.AddLessOrEqual(elapsed, problem.horizonSeconds);
    for (int u = 0; u < n; ++u) {
        if (problem.finishSystem >= 0) {
            model.AddEquality(balance[u], int(u == 0) - int(u == problem.finishSystem));
        } else {
            model.AddEquality(balance[u] + model.NewBoolVar(), int(u == 0));
        }
    }
    const auto constrainPartition = [&](auto isInside) {
        sat::LinearExpr trips, visits, crossingParcels;
        for (auto& leg : legs) {
            if (!isInside(leg.from) && isInside(leg.to)) {
                trips += leg.count;
            }
        }
        std::vector<int> crossing;
        int incident = 0;
        for (int i = 0; i < int(problem.tasks.size()); ++i) {
            const auto& job = problem.tasks[i];
            int from = job.kind == TaskKind::Aboard ? 0 : job.pickup;
            if (isInside(from) || isInside(job.delivery)) {
                visits += selected[i];
                ++incident;
            }
            if (!isInside(from) && isInside(job.delivery)) {
                crossing.push_back(i);
                crossingParcels += selected[i];
            }
        }
        if (!isInside(0)) {
            if (problem.finishSystem >= 0 && isInside(problem.finishSystem)) {
                model.AddGreaterOrEqual(trips, 1);
            } else if (incident) {
                model.AddLessOrEqual(visits, incident * trips);
            }
        }
        if (crossing.empty()) {
            return;
        }
        if (problem.parcelLimit < int(crossing.size())) {
            model.AddLessOrEqual(crossingParcels, problem.parcelLimit * trips);
        }
        addCapacityConstraints(*this, crossing, trips, false);
        if (problem.rollingCollateral) {
            addCapacityConstraints(*this, crossing, trips, true);
        }
    };
    // Small maps admit all cuts. For larger maps use the same flow model
    // with port boundaries and successive distance bands around the terminals.
    if (n <= 10) {
        // Disconnected groups are already covered by their component cuts.
        std::vector<unsigned> neighbors(n);
        for (const auto& leg : legs) {
            neighbors[leg.from] |= 1u << leg.to;
            neighbors[leg.to] |= 1u << leg.from;
        }
        auto isConnected = [&](unsigned side) {
            unsigned reached = 1u << std::countr_zero(side);
            for (unsigned pending = reached; pending;) {
                unsigned next = neighbors[std::countr_zero(pending)] & side & ~reached;
                reached |= next;
                pending = (pending & (pending - 1)) | next;
            }
            return reached == side;
        };
        unsigned all = (1u << n) - 1;
        for (unsigned side = 1; side < all; ++side) {
            if (!isConnected(side) || !isConnected(all ^ side)) {
                continue;
            }
            if (Clock::now() >= deadline) {
                return;
            }
            constrainPartition([&](int i) { return (side >> i) & 1u; });
        }
        return;
    }
    for (int u = 0; u < n; ++u) {
        if (Clock::now() >= deadline) {
            return;
        }
        constrainPartition([&](int i) { return i == u; });
        constrainPartition([&](int i) { return i != u; });
    }
    auto constrainDistanceBands = [&](const std::vector<int>& distances) {
        std::set<int> levels(distances.begin(), distances.end());
        for (int level : levels) {
            if (Clock::now() >= deadline) {
                return;
            }
            if (level == 0) {
                continue;
            }
            constrainPartition([&](int i) { return distances[i] >= level; });
            constrainPartition([&](int i) { return distances[i] < level; });
        }
    };
    constrainDistanceBands(problem.distance[0]);
    if (problem.finishSystem > 0) {
        constrainDistanceBands(problem.distance[problem.finishSystem]);
    }
}
} // namespace courier
