#include "system_itineraries.hpp"
#include "itinerary_assignment.hpp"
#include "itinerary_bounds.hpp"
#include <future>
#include <map>
#include <mutex>
#include <thread>

namespace courier {
namespace itinerary {
namespace {
constexpr int halfLength = (maxLegs + 1) / 2;
constexpr std::size_t indexBudget = std::size_t{64} * 1024 * 1024;

struct Endpoints {
    Mask pickup[maxSystems] = {}, delivery[maxSystems] = {}, all = 0;
    explicit Endpoints(const IndexedRouteProblem& problem) {
        for (int i = 0; i < int(problem.tasks.size()); ++i) {
            Mask bit = Mask{1} << i;
            const auto& job = problem.tasks[i];
            pickup[job.pickup] |= bit;
            delivery[job.delivery] |= bit;
            all |= bit;
        }
    }
};

// Read the outward path from the start, the return path backwards from
// the finish. A job can be served entirely in one half, or span the join.
struct ReachableJobs {
    Mask seen = 0, served = 0;
    void visit(Mask origins, Mask destinations) {
        served |= seen & destinations;
        seen |= origins;
    }
};
struct HalfPath {
    std::uint8_t system[halfLength + 1];
    ReachableJobs forward, backward;
    Mask before[halfLength], after[halfLength];
};
struct HalfKey {
    int system, legs, jumps;
    Crossings crossings;
    auto operator<=>(const HalfKey&) const = default;
};
using Groups = std::map<HalfKey, std::vector<HalfPath>>;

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

Crossings add(Crossings counts, const Crossings& more) {
    for (int i = 0; i < maxCuts; ++i)
        counts[i] += more[i];
    return counts;
}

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

struct Join {
    const TripBound& bound;
    const std::vector<HalfPath>& outward;
    const std::vector<HalfPath>& returning;
    int left, right;
};

void searchMatchingHalves(const Join& join, const IndexedRouteProblem& problem,
                          const Endpoints& jobs, BestRoute& best) {
    const auto& [bound, outward, returning, left, right] = join;
    for (const auto& a : outward)
        for (const auto& b : returning) {
            best.countState();
            ReachableJobs prefix = a.forward, suffix = b.backward;
            Mask possible = prefix.served | suffix.served | (prefix.seen & suffix.seen);
            Amount gap =
                bound.ceiling - (best.reward + 1) * scale - bound.missing(jobs.all ^ possible);
            if (gap < 0) continue;
            // A job that cannot finish on either side of a leg must ride it.
            bool fits = true;
            for (int i = 0; i < right; ++i) {
                if (i < left) {
                    int k = left - i - 1, u = a.system[k];
                    Mask required = possible & ~(a.before[k] | suffix.served);
                    if (bound.aboard(required) > gap + bound.legAllowance) {
                        fits = false;
                        break;
                    }
                    suffix.visit(jobs.delivery[u], jobs.pickup[u]);
                }
                int k = right - i - 1, v = b.system[k];
                Mask required = possible & ~(b.after[k] | prefix.served);
                if (bound.aboard(required) > gap + bound.legAllowance) {
                    fits = false;
                    break;
                }
                prefix.visit(jobs.pickup[v], jobs.delivery[v]);
            }
            if (!fits) continue;
            unsigned visits[maxSystems];
            std::fill_n(visits, problem.distance.size(), 0u);
            for (int i = 0; i <= left; ++i)
                visits[a.system[i]] |= 1u << i;
            for (int i = 0; i < right; ++i)
                visits[b.system[i]] |= 1u << (left + right - i);
            assignContracts(problem, visits, left + right, bound.jobLimit, best);
        }
}

RewardSearchResult searchJoins(const IndexedRouteProblem& problem, const Endpoints& jobs,
                               std::span<const Join> joins, Amount floor,
                               Clock::time_point deadline, int workers) {
    // Publish improvements between groups. Workers search independently
    // inside a group, so the inner loop never needs synchronization.
    std::mutex queue;
    std::size_t next = 0;
    BestRoute best{floor, std::nullopt, 0, deadline};
    bool complete = true;
    auto run = [&] {
        std::unique_lock lock(queue);
        while (complete && next < joins.size()) {
            const auto& group = joins[next++];
            BestRoute local{best.reward, std::nullopt, 0, deadline};
            lock.unlock();
            bool finished = true;
            try {
                if (Clock::now() >= deadline) throw SearchTimeout{};
                searchMatchingHalves(group, problem, jobs, local);
            } catch (const SearchTimeout&) {
                finished = false;
            }
            lock.lock();
            complete &= finished;
            best.states += local.states;
            if (local.reward > best.reward) {
                best.reward = local.reward;
                best.visits = std::move(local.visits);
            }
        }
    };
    std::vector<std::future<void>> pending;
    int count = std::min({workers, int(joins.size()), int(std::thread::hardware_concurrency())});
    for (int i = 1; i < count; ++i)
        pending.push_back(std::async(std::launch::async, run));
    run();
    for (auto& task : pending)
        task.get();
    return {complete, best.reward, std::move(best.visits), best.states};
}
} // namespace
} // namespace itinerary

ItineraryAttempt searchSystemItineraries(const IndexedRouteProblem& problem, Amount rewardFloor,
                                         Clock::time_point deadline, int workers) {
    using namespace itinerary;
    if (rewardFloor < 0) return "no incumbent";
    if (!problem.rollingCollateral) return "locked collateral";
    if (problem.finishSystem != 0) return "not a round trip";
    if (!problem.symmetric) return "asymmetric distances";
    if (problem.mandatoryCount) return "mandatory stops";
    if (problem.tasks.size() > maxTasks) return "task mask";
    if (problem.distance.size() > maxSystems) return "system index";
    // Jobs are sorted by reward. Even taking the most lucrative first,
    // a winning route needs this much service time before it can travel.
    int minimumJobs = 0;
    Amount total = 0;
    for (const auto& job : problem.tasks) {
        if (job.pickup == job.delivery) return "local delivery";
        if (job.latestPickup < problem.horizonSeconds || job.deliveryLimit < problem.horizonSeconds)
            return "time windows";
        if (job.volume > problem.cargoCapacity) return "oversize cargo";
        if (total <= rewardFloor) ++minimumJobs;
        total += job.reward;
    }
    // Leave headroom for fixed-point prices and the sum of all load gradients.
    if (total <= rewardFloor) return "total reward reached";
    if (total > (Amount{1} << 54) / scale || problem.cargoCapacity > (Amount{1} << 48))
        return "price precision";
    int shortest = std::numeric_limits<int>::max();
    for (int i = 0; i < int(problem.distance.size()); ++i)
        for (int j = 0; j < i; ++j)
            shortest = std::min(shortest, problem.distance[i][j]);
    if (!shortest) return "zero distance";
    int jumps = problem.jumpBudget(minimumJobs);
    int legs = jumps / shortest;
    // Use visits when any improvement needs more contracts than travel legs.
    if (legs < 2 || legs > maxLegs) return "leg count";
    if (legs >= minimumJobs) return "sparse trip";
    try {
        Endpoints jobs(problem);
        auto cuts = partitionJumpDistances(problem);
        if (cuts.size() > maxCuts) cuts.resize(maxCuts);
        Groups groups;
        if (!enumerateHalves(groups, problem, jobs, cuts, legs, jumps, deadline))
            return "path index budget";
        std::map<TripProfile, std::unique_ptr<TripBound>> bounds;
        std::vector<Join> joins;
        std::size_t tableBytes = 0;
        // Split every walk at its middle visit, giving the extra leg of
        // an odd walk to the return half. No padding or assumed tour length.
        for (const auto& [a, outward] : groups) {
            if (Clock::now() >= deadline) throw SearchTimeout{};
            if (!a.legs) continue;
            for (const auto& [b, returning] : groups) {
                if (a.system != b.system || b.legs < a.legs || b.legs > a.legs + 1 ||
                    a.jumps + b.jumps > jumps)
                    continue;
                TripProfile key{a.jumps + b.jumps, add(a.crossings, b.crossings)};
                auto [it, inserted] = bounds.try_emplace(key);
                if (inserted) {
                    if (Clock::now() >= deadline) throw SearchTimeout{};
                    it->second = boundTrips(problem, cuts, key, rewardFloor);
                    tableBytes += sizeof(TripProfile) + (it->second ? sizeof(TripBound) : 0);
                }
                if (tableBytes + joins.size() * sizeof(Join) > indexBudget)
                    return "join index budget";
                if (it->second) joins.push_back({*it->second, outward, returning, a.legs, b.legs});
            }
        }
        return searchJoins(problem, jobs, joins, rewardFloor, deadline, workers);
    } catch (const SearchTimeout&) {
        return RewardSearchResult{false, rewardFloor, std::nullopt, 0};
    }
}
} // namespace courier
