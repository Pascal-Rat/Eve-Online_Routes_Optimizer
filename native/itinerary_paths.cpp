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
    int n = int(distance.size());
    std::vector<std::vector<Edge>> edges(n);
    for (int u = 0; u < n; ++u)
        for (int v = 0; v < n; ++v) {
            if (u == v) continue;
            bool direct = true;
            for (int k = 0; k < n; ++k)
                if (k != u && k != v && distance[u][v] == distance[u][k] + distance[k][v])
                    direct = false;
            if (!direct) continue;
            Edge edge{v, distance[u][v], {}};
            for (int i = 0; i < int(cuts.size()); ++i)
                edge.crossings[i] = cuts[i].sideOf(u) != cuts[i].sideOf(v);
            edges[u].push_back(edge);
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
        for (int u = 0; u < int(edges.size()); ++u)
            if (midpoint[u])
                for (const auto& edge : edges[u])
                    reachable[edge.to] = true;
        midpoint = reachable;
    }
    HalfPath path{};
    std::size_t stored = 0;
    auto extend = [&](auto& self, HalfKey key, ReachableJobs forward,
                      ReachableJobs backward) -> bool {
        const int u = key.system, i = key.legs;
        if (key.jumps + problem.distance[u][0] > jumps) return true;
        if (i > legs / 2 && !midpoint[u]) return true;
        if (++stored % 1024 == 0 && Clock::now() >= deadline) throw SearchTimeout{};
        // A memory safeguard for the path index. Fall back to the streaming
        // manifest search without removing jobs or shortening the horizon.
        if (stored * sizeof(HalfPath) > indexBudget) return false;
        path.system[i] = std::uint8_t(u);
        forward.visit(jobs.pickup[u], jobs.delivery[u]);
        backward.visit(jobs.delivery[u], jobs.pickup[u]);
        path.forward = forward;
        path.backward = backward;
        groups[key].push_back(path);
        if (i == (legs + 1) / 2) return true;
        path.before[i] = forward.served;
        path.after[i] = backward.served;
        for (const auto& edge : edges[u]) {
            HalfKey next{edge.to, i + 1, key.jumps + edge.jumps,
                         add(key.crossings, edge.crossings)};
            if (!self(self, next, forward, backward)) return false;
        }
        return true;
    };
    return extend(extend, HalfKey{}, {}, {});
}

} // namespace courier::itinerary
