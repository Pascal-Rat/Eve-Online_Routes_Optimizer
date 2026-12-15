#include "model.hpp"
#include <absl/numeric/int128.h>
#include <numeric>
#include <set>

namespace courier {
namespace {
// Work products can exceed a CP-SAT integer even when each job fits. Do all
// sizing in a wider type and skip optional constraints we cannot encode safely.
using Wide = absl::int128;
constexpr Amount limit = Amount{1} << 62;
struct Shipment {
    int index, from, to;
    Amount load;
};
struct Resource {
    Amount capacity;
    std::vector<Shipment> items;
};

std::vector<Resource> resources(const Problem& p) {
    std::vector<Resource> result;
    auto add = [&](Amount capacity, bool collateral, auto load) {
        if (capacity <= 0) return;
        Resource resource{capacity, {}};
        Amount divisor = capacity;
        for (int i = 0; i < int(p.jobs.size()); ++i) {
            const auto& job = p.jobs[i];
            if (job.kind == Kind::Waypoint) continue;
            Amount demand = load(job);
            if (!demand) continue;
            // Accepted collateral is reserved at departure, even before pickup.
            bool aboard = job.kind == Kind::Aboard || (collateral && i < p.mandatory);
            resource.items.push_back({i, aboard ? 0 : job.pickup, job.delivery, demand});
            divisor = std::gcd(divisor, demand);
        }
        if (resource.items.empty()) return;
        resource.capacity /= divisor;
        for (auto& item : resource.items)
            item.load /= divisor;
        result.push_back(std::move(resource));
    };
    if (p.parcels < int(p.jobs.size())) add(p.parcels, false, [](const Job&) { return 1; });
    for (bool collateral : {false, true}) {
        if (collateral && !p.rolling) continue;
        auto size = [&](const Job& j) { return collateral ? j.collateral : j.volume; };
        Amount capacity = collateral ? p.budget : p.capacity;
        add(capacity, collateral, size);
        for (int k : {1, 2, 3}) {
            // At most k parcels larger than C/(k+1) fit together.
            Amount threshold = capacity / (k + 1);
            add(k, collateral, [&](const Job& j) { return size(j) > threshold; });
            // A parcel larger than C-t can only have companions below t.
            // Treat it as a full load and ignore such small companions.
            if (threshold > 0)
                add(capacity, collateral, [&](const Job& j) {
                    Amount value = size(j);
                    if (value < threshold) return Amount{0};
                    return value > capacity - threshold ? capacity : value;
                });
        }
    }
    return result;
}

// A parcel must make at least this much progress while on board. On a
// fixed-end route positive progress is (travel + terminal displacement)/2.
void addWork(TourModel& tour, const Resource& resource, int pivot, int sign) {
    const auto& p = tour.p;
    const auto& distance = p.distance[pivot];
    Amount delta = sign ? sign * (distance[p.finish] - distance[0]) : 0;
    Wide rhs = Wide(resource.capacity) * (p.horizon + Amount(p.jump) * delta);
    Wide upper = Wide(resource.capacity) * 2 * p.service * p.jobs.size();
    if (rhs >= limit || rhs <= -limit || upper >= limit) return;
    sat::LinearExpr work = resource.capacity * tour.service;
    for (auto [i, from, to, load] : resource.items) {
        int travel =
            sign ? 2 * std::max(0, sign * (distance[to] - distance[from])) : p.distance[from][to];
        Wide value = Wide(load) * travel * p.jump;
        upper += value;
        if (upper >= limit) return;
        if (value) work += static_cast<Amount>(value) * tour.selected[i];
    }
    if (upper > rhs) tour.model.AddLessOrEqual(work, static_cast<Amount>(rhs));
}

void addDemand(TourModel& tour, const Resource& resource, const std::vector<int>& distance,
               int level, bool fromOutside, sat::IntVar trips) {
    Wide magnitude = Wide(resource.capacity) * (tour.p.horizon / tour.p.jump);
    sat::LinearExpr demand;
    bool any = false;
    for (auto [i, from, to, load] : resource.items) {
        if ((distance[from] >= level) != fromOutside || (distance[to] >= level) == fromOutside)
            continue;
        magnitude += load;
        if (magnitude >= limit) return;
        any = true;
        demand += load * tour.selected[i];
    }
    if (any) tour.model.AddLessOrEqual(demand, resource.capacity * trips);
}

// A gate crosses at most one distance layer. Count integer trips in each
// direction, with one shared time budget across disjoint layers of this pivot.
void addCrossings(TourModel& tour, const std::vector<Resource>& loads, int pivot) {
    const auto& p = tour.p;
    const auto& distance = p.distance[pivot];
    std::set<int> levels(distance.begin(), distance.end());
    int maxTrips = p.horizon / p.jump, low = 0;
    sat::LinearExpr elapsed = tour.service;
    for (int high : levels) {
        if (!high) continue;
        if (Clock::now() >= tour.end) return;
        auto out = tour.model.NewIntVar(operations_research::Domain(0, maxTrips));
        auto in = tour.model.NewIntVar(operations_research::Domain(0, maxTrips));
        elapsed += Amount(p.jump) * (high - low) * (out + in);
        low = high;
        auto finishSide = out - in + int(distance[0] >= high);
        if (p.finish < 0)
            tour.model.AddLinearConstraint(finishSide, operations_research::Domain(0, 1));
        else
            tour.model.AddEquality(finishSide, int(distance[p.finish] >= high));
        if (!tour.stops.empty()) {
            int outward = 0, inward = 0;
            bool outside = distance[0] >= high;
            for (int system : tour.stops) {
                bool next = distance[system] >= high;
                outward += !outside && next;
                inward += outside && !next;
                outside = next;
            }
            tour.model.AddHint(out, outward);
            tour.model.AddHint(in, inward);
        }
        for (const auto& resource : loads) {
            addDemand(tour, resource, distance, high, false, out);
            addDemand(tour, resource, distance, high, true, in);
        }
    }
    tour.model.AddLessOrEqual(elapsed, p.horizon);
}
} // namespace

void TourModel::addTransport() {
    auto loads = resources(p);
    for (const auto& resource : loads) {
        addWork(*this, resource, 0, 0);
        if (p.finish < 0 || !p.symmetric) continue;
        for (int pivot = 0; pivot < int(p.distance.size()); ++pivot) {
            if (Clock::now() >= end) return;
            addWork(*this, resource, pivot, 1);
            addWork(*this, resource, pivot, -1);
        }
    }
    if (!p.symmetric) return;
    addCrossings(*this, loads, 0);
    if (p.finish > 0) addCrossings(*this, loads, p.finish);
}
} // namespace courier
