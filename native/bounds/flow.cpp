#include "model.hpp"
#include <set>
#include <bit>

namespace courier {
namespace {
struct Leg {
    int from, to;
    sat::IntVar count;
};

// A route has at most two service stops per job plus a terminal leg.
// Split a leg at intermediate systems lying on a shortest path. Each
// original leg uses any resulting directed arc at most once.
bool indirect(const Matrix& distance, int from, int to) {
    for (int k = 0; k < int(distance.size()); ++k)
        if (distance[from][k] && distance[k][to] &&
            distance[from][k] + distance[k][to] == distance[from][to])
            return true;
    return false;
}

void addLoad(TourModel& tour, const std::vector<int>& jobs, const sat::LinearExpr& trips,
             bool collateral) {
    const auto& p = tour.p;
    Amount capacity = collateral ? p.budget : p.capacity;
    // Keep the entire linear expression within CP-SAT's integer range.
    Amount systems = p.distance.size();
    Amount possibleLegs = systems * systems * (2 * Amount(p.jobs.size()) + 1);
    if (capacity > (Amount{1} << 62) / (possibleLegs + int(p.jobs.size()))) return;
    sat::LinearExpr total, large[3];
    for (int i : jobs) {
        const auto& job = p.jobs[i];
        Amount value = collateral ? job.collateral : job.volume;
        if (value > capacity) {
            tour.model.AddEquality(tour.selected[i], 0);
            continue;
        }
        total += value * tour.selected[i];
        for (int k = 1; k <= 3; ++k)
            if (value > capacity / (k + 1)) large[k - 1] += tour.selected[i];
    }
    tour.model.AddLessOrEqual(total, capacity * trips);
    for (int k = 1; k <= 3; ++k)
        tour.model.AddLessOrEqual(large[k - 1], k * trips);
}
} // namespace

// Count repeated trips explicitly. For each partition, all shipments whose
// endpoints are on opposite sides have to cross in their delivery direction.
void TourModel::addFlow() {
    int n = int(p.distance.size());
    std::vector<Leg> legs;
    std::vector<sat::LinearExpr> balance(n);
    sat::LinearExpr elapsed = service;
    for (int u = 0; u < n; ++u) {
        if (Clock::now() >= end) return;
        for (int v = 0; v < n; ++v) {
            if (u == v || indirect(p.distance, u, v)) continue;
            Amount cost = Amount(p.distance[u][v]) * p.jump;
            int limit = 2 * int(p.jobs.size()) + 1;
            if (cost) limit = std::min(limit, int(p.horizon / cost));
            if (!limit) continue;
            auto trips = model.NewIntVar(operations_research::Domain(0, limit));
            legs.push_back({u, v, trips});
            balance[u] += trips;
            balance[v] -= trips;
            elapsed += cost * trips;
        }
    }
    model.AddLessOrEqual(elapsed, p.horizon);
    for (int u = 0; u < n; ++u) {
        if (p.finish >= 0)
            model.AddEquality(balance[u], int(u == 0) - int(u == p.finish));
        else
            model.AddEquality(balance[u] + model.NewBoolVar(), int(u == 0));
    }
    const auto constrain = [&](auto inside) {
        sat::LinearExpr trips, visits, parcels;
        for (auto& leg : legs)
            if (!inside(leg.from) && inside(leg.to)) trips += leg.count;
        std::vector<int> crossing;
        int incident = 0;
        for (int i = 0; i < int(p.jobs.size()); ++i) {
            const auto& job = p.jobs[i];
            int from = job.kind == Kind::Aboard ? 0 : job.pickup;
            if (inside(from) || inside(job.delivery)) {
                visits += selected[i];
                ++incident;
            }
            if (!inside(from) && inside(job.delivery)) {
                crossing.push_back(i);
                parcels += selected[i];
            }
        }
        if (!inside(0)) {
            if (p.finish >= 0 && inside(p.finish))
                model.AddGreaterOrEqual(trips, 1);
            else if (incident)
                model.AddLessOrEqual(visits, incident * trips);
        }
        if (crossing.empty()) return;
        if (p.parcels < int(crossing.size())) model.AddLessOrEqual(parcels, p.parcels * trips);
        addLoad(*this, crossing, trips, false);
        if (p.rolling) addLoad(*this, crossing, trips, true);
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
        auto connected = [&](unsigned side) {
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
            if (!connected(side) || !connected(all ^ side)) continue;
            if (Clock::now() >= end) return;
            constrain([&](int i) { return (side >> i) & 1u; });
        }
        return;
    }
    for (int u = 0; u < n; ++u) {
        if (Clock::now() >= end) return;
        constrain([&](int i) { return i == u; });
        constrain([&](int i) { return i != u; });
    }
    auto bands = [&](const std::vector<int>& distances) {
        std::set<int> levels(distances.begin(), distances.end());
        for (int level : levels) {
            if (Clock::now() >= end) return;
            if (level == 0) continue;
            constrain([&](int i) { return distances[i] >= level; });
            constrain([&](int i) { return distances[i] < level; });
        }
    };
    bands(p.distance[0]);
    if (p.finish > 0) bands(p.distance[p.finish]);
}
} // namespace courier
