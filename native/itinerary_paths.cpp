#include "itinerary_paths.hpp"

namespace courier::itinerary {
namespace {
struct Edge {
    int to, jumps;
    Crossings crossings;
};

// Any shortest leg through another endpoint can be expanded into two
// legs for free. Visiting in transit incurs no pickup or delivery time.
std::vector<std::vector<Edge>> elementaryLegs(const JumpMatrix& distance,
                                              std::span<const WeightedPartition> cuts) {
    int systemCount = int(distance.size());
    std::vector<std::vector<Edge>> edges(systemCount);
    for (int from = 0; from < systemCount; ++from) {
        for (int to = 0; to < systemCount; ++to) {
            if (from == to) {
                continue;
            }
            bool direct = true;
            for (int via = 0; via < systemCount; ++via) {
                if (via != from && via != to &&
                    distance[from][to] == distance[from][via] + distance[via][to]) {
                    direct = false;
                }
            }
            if (!direct) {
                continue;
            }
            Edge edge{to, distance[from][to], {}};
            for (int cut = 0; cut < int(cuts.size()); ++cut) {
                edge.crossings[cut] = cuts[cut].sideOf(from) != cuts[cut].sideOf(to);
            }
            edges[from].push_back(edge);
        }
    }
    return edges;
}

} // namespace

bool enumerateHalves(Groups& groups, const IndexedRouteProblem& problem, const Endpoints& jobs,
                     std::span<const WeightedPartition> cuts, int legs, int jumps,
                     Clock::time_point deadline) {
    auto edges = elementaryLegs(problem.distance, cuts);
    // An odd tour has one longer half. Only index that extra leg when
    // its midpoint is reachable with one fewer leg. A bipartite map,
    // for example, admits only even return trips.
    std::array<bool, maxSystems> midpoint{};
    midpoint[0] = true;
    for (int step = 0; step < legs / 2; ++step) {
        std::array<bool, maxSystems> reachable{};
        for (int system = 0; system < int(edges.size()); ++system) {
            if (midpoint[system]) {
                for (const auto& edge : edges[system]) {
                    reachable[edge.to] = true;
                }
            }
        }
        midpoint = reachable;
    }
    HalfPath path{};
    std::size_t stored = 0;
    auto extend = [&](auto& self, HalfKey key, ReachableJobs forward,
                      ReachableJobs backward) -> bool {
        const int system = key.system, depth = key.legs;
        // Even a direct return to the depot must fit the remaining jump budget.
        if (key.jumps + problem.distance[system][0] > jumps) {
            return true;
        }
        if (depth > legs / 2 && !midpoint[system]) {
            return true;
        }
        if (++stored % 1024 == 0 && Clock::now() >= deadline) {
            throw SearchTimeout{};
        }
        // A memory safeguard for the path index. Fall back to the streaming
        // manifest search without removing jobs or shortening the horizon.
        if (stored * sizeof(HalfPath) > indexBudget) {
            return false;
        }
        path.system[depth] = std::uint8_t(system);
        forward.visit(jobs.pickup[system], jobs.delivery[system]);
        backward.visit(jobs.delivery[system], jobs.pickup[system]);
        path.forward = forward;
        path.backward = backward;
        groups[key].push_back(path);
        if (depth == (legs + 1) / 2) {
            return true;
        }
        path.before[depth] = forward.served;
        path.after[depth] = backward.served;
        for (const auto& edge : edges[system]) {
            HalfKey next{edge.to, depth + 1, key.jumps + edge.jumps,
                         add(key.crossings, edge.crossings)};
            if (!self(self, next, forward, backward)) {
                return false;
            }
        }
        return true;
    };
    return extend(extend, HalfKey{}, {}, {});
}

} // namespace courier::itinerary
