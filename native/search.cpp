#include "problem.hpp"
#include <bit>
#include <limits>
#include <numeric>

namespace courier {
namespace {
using Mask = std::uint32_t;
constexpr int slots = Problem::maxTasks;
struct Interrupted {};

// The two masks identify every outstanding task in one fixed selection. Together with
// the system they fit in 64 bits. Collisions evict entries, never certify a match.
struct Arrival {
    std::uint64_t key, query;
    int jumps;
};

class Search {
    const Problem& p;
    const Clock::time_point end;
    const int cacheBits;
    std::vector<Arrival> cache;
    // Per-selection travel bounds, reused at every node of the visit search.
    struct Leg {
        int pickup, delivery;
        int viaDelivery; // Jumps from pickup to delivery and on to the finish.
        int heavyReturn; // Dedicated round trip, or -1 if this parcel can share.
    };
    std::array<Leg, slots> legs{};
    std::array<int, slots> forced{};
    std::vector<Mask> deliveries;
    std::array<int, std::size_t{2} * slots> path{};
    std::array<Amount, slots> accepted{};
    std::uint64_t query = 0, states = 0;
    int jumpLimit = 0, jumpsUsed = 0, length = 0;
    Amount best;
    std::optional<Route> route;

    void checkTime() const {
        if (Clock::now() >= end) throw Interrupted{};
    }

    bool dominated(int here, Mask waiting, Mask aboard, int jumps) {
        // With a binding relative deadline, identical cargo can have different ages.
        // Only eight bits of the cache key belong to the system.
        if (here >= 256 || (aboard && p.relativeWindows)) return false;
        const auto key = ((std::uint64_t(waiting) << slots | aboard) << 8) | here;
        auto& entry = cache[(key * 11400714819323198485ull) >> (64 - cacheBits)];
        if (entry.query == query && entry.key == key && entry.jumps <= jumps) return true;
        entry = {key, query, jumps};
        return false;
    }

    bool reachable(int here, Mask waiting, Mask aboard, int room) const {
        const auto& from = p.distance[here];
        int returns = 0;
        bool carryingHeavy = false;
        for (Mask bits = waiting; bits; bits &= bits - 1) {
            const auto& leg = legs[std::countr_zero(bits)];
            if (from[leg.pickup] + leg.viaDelivery > room) return false;
            if (leg.heavyReturn >= 0) returns += leg.heavyReturn;
        }
        for (Mask bits = aboard; bits; bits &= bits - 1) {
            const auto& leg = legs[std::countr_zero(bits)];
            if (from[leg.delivery] + p.home(leg.delivery) > room) return false;
            carryingHeavy |= leg.heavyReturn >= 0;
        }
        // Each delivery over half capacity to the finish needs a separate trip.
        // Starting away from it saves at most the distance back to it.
        return returns + (carryingHeavy ? p.home(here) : -p.home(here)) <= room;
    }

    template <bool timed>
    bool visit(int here, Mask waiting, Mask aboard, Amount load, Amount locked, int jumps,
               int depth, Amount elapsed) {
        if (++states % 8192 == 0) checkTime();
        if (jumps > jumpLimit) return false;
        // An early unload can delay a time-sensitive pickup. Only combine drops
        // when all deadlines are redundant given the horizon.
        if constexpr (!timed) {
            for (Mask local = aboard & deliveries[here]; local; local &= local - 1) {
                int i = std::countr_zero(local);
                auto& job = p.jobs[forced[i]];
                aboard ^= 1u << i;
                load -= job.volume;
                if (p.rolling) locked -= job.collateral;
                path[depth++] = -1 - forced[i];
            }
        }
        if (!waiting && !aboard) {
            length = depth;
            jumpsUsed = jumps + p.home(here);
            return jumpsUsed <= jumpLimit;
        }
        if (dominated(here, waiting, aboard, jumps) ||
            !reachable(here, waiting, aboard, jumpLimit - jumps))
            return false;

        const auto& from = p.distance[here];
        for (Mask bits = aboard; bits;) {
            int i = std::countr_zero(bits);
            const auto& job = p.jobs[forced[i]];
            int to = job.delivery;
            if constexpr (timed) {
                bits &= bits - 1;
                Amount completion = elapsed + Amount(from[to]) * p.jump + p.service;
                Amount due = p.acceptedAtPickup(job) ? accepted[i] + job.due : job.due;
                if (completion > due) return false; // Even going there directly is too late.
                path[depth] = -1 - forced[i];
                if (visit<true>(to, waiting, aboard ^ (1u << i), load - job.volume,
                                locked - (p.rolling ? job.collateral : 0), jumps + from[to],
                                depth + 1, completion))
                    return true;
            } else {
                bits &= ~deliveries[to];
                if (visit<false>(to, waiting, aboard, load, locked, jumps + from[to], depth, 0))
                    return true;
            }
        }
        for (Mask bits = waiting; bits; bits &= bits - 1) {
            int i = std::countr_zero(bits);
            int j = forced[i];
            const auto& job = p.jobs[j];
            bool marker = job.kind == Kind::Waypoint;
            if (!marker && (std::popcount(aboard) >= p.parcels || job.volume > p.capacity - load))
                continue;
            Amount cost = p.acceptedAtPickup(job) ? job.collateral : 0;
            if (cost > p.budget - locked) continue;
            int to = job.pickup;
            Amount completion = 0;
            if constexpr (timed) {
                Amount arrival = elapsed + Amount(from[to]) * p.jump;
                if (arrival > job.lastPickup) return false;
                accepted[i] = arrival;
                completion = arrival + (marker ? 0 : p.service);
            }
            path[depth] = 1 + j;
            Mask bit = 1u << i;
            if (visit<timed>(to, waiting ^ bit, marker ? aboard : aboard | bit, load + job.volume,
                             locked + cost, jumps + from[to], depth + 1, completion))
                return true;
        }
        return false;
    }

    bool fits(int count, int finalCount, int maxJumps = std::numeric_limits<int>::max()) {
        if (++query % 512 == 0) checkTime();
        std::fill(deliveries.begin(), deliveries.end(), 0);
        Mask aboard = 0;
        int stops = 2 * finalCount;
        bool timed = false;
        for (int i = 0; i < count; ++i) {
            const auto& job = p.jobs[forced[i]];
            if (job.kind == Kind::Waypoint) stops -= 2;
            if (job.kind == Kind::Aboard) {
                aboard |= 1u << i;
                --stops;
            }
            timed |= job.lastPickup < p.horizon || job.due < p.horizon;
            bool heavyReturn =
                p.symmetric && job.delivery == p.finish && job.volume > p.capacity / 2;
            legs[i] = {job.pickup, job.delivery,
                       p.distance[job.pickup][job.delivery] + p.home(job.delivery),
                       heavyReturn ? 2 * p.home(job.pickup) : -1};
            deliveries[job.delivery] |= 1u << i;
        }
        Amount available = p.horizon - Amount(stops) * p.service;
        if (available < 0) return false;
        jumpLimit = std::min(maxJumps, int(available / p.jump));
        Mask waiting = ((1u << count) - 1) ^ aboard;
        if (timed) return visit<true>(0, waiting, aboard, p.initialLoad, p.reserved, 0, 0, 0);
        return visit<false>(0, waiting, aboard, p.initialLoad, p.reserved, 0, 0, 0);
    }

    void remember(Amount reward) {
        best = reward;
        route.emplace(path.begin(), path.begin() + length);
    }

    void select(int count, const std::vector<int>& pool, Amount reward, Amount funds) {
        std::vector<Amount> prefix{reward};
        for (int j : pool)
            prefix.push_back(prefix.back() + p.jobs[j].reward);
        Amount available = reward;
        std::vector<int> kept;
        for (int i = 0; i < int(pool.size()); ++i) {
            if (available + (prefix.back() - prefix[i]) <= best) return;
            int j = pool[i];
            const auto& job = p.jobs[j];
            if (!p.rolling && job.collateral > funds) continue;
            // Reserve service time for the minimum number of additional jobs needed
            // to improve the incumbent. Count this candidate only once.
            auto needed = [&](Amount target) {
                return int(std::upper_bound(prefix.begin(), prefix.end(), target) - prefix.begin());
            };
            int others = needed(best - job.reward);
            int extra = others <= i ? others + 1 : needed(best);
            if (count == slots) throw Interrupted{};
            forced[count] = j;
            // Removing other jobs shortens travel and cannot increase the age of
            // a parcel or the amount of collateral in use at any remaining stop.
            if (!fits(count + 1, count + extra)) continue;
            if (reward + job.reward > best) remember(reward + job.reward);
            kept.push_back(j);
            available += job.reward;
        }
        for (auto it = kept.begin(); it != kept.end() && available > best; ++it) {
            forced[count] = *it;
            const auto& job = p.jobs[*it];
            select(count + 1, {it + 1, kept.end()}, reward + job.reward,
                   funds - (p.rolling ? 0 : job.collateral));
            available -= job.reward;
        }
    }

  public:
    Search(const Problem& problem, Amount floor, double seconds)
        : p(problem), end(deadline(seconds)), cacheBits(p.jobs.size() <= 10 ? 12 : 16),
          cache(1 << cacheBits), deliveries(p.distance.size()), best(floor) {}

    // Service time is fixed for the winner. Each successful search removes at least one jump.
    Refinement shorten(const std::vector<int>& selected, int jumps) {
        if (p.mandatory + selected.size() > slots) return {false, std::nullopt};
        int count = p.mandatory;
        std::iota(forced.begin(), forced.begin() + count, 0);
        int previous = count - 1;
        for (int index : selected) {
            if (index <= previous || index >= int(p.jobs.size()))
                throw std::invalid_argument("invalid fixed job selection");
            forced[count++] = index;
            previous = index;
        }
        try {
            while (jumps > 0) {
                checkTime();
                if (!fits(count, count, jumps - 1)) break;
                route.emplace(path.begin(), path.begin() + length);
                jumps = jumpsUsed;
            }
            return {true, route};
        } catch (const Interrupted&) {
            return {false, route};
        }
    }

    Result run() {

        try {
            checkTime();
            if (p.mandatory > slots) throw Interrupted{};
            std::iota(forced.begin(), forced.begin() + p.mandatory, 0);
            if (best < 0 && !fits(p.mandatory, p.mandatory))
                return {true, -1, std::nullopt, states};
            if (best < 0) remember(p.committed);
            std::vector<int> pool(p.jobs.size() - p.mandatory);
            std::iota(pool.begin(), pool.end(), p.mandatory);
            select(p.mandatory, pool, p.committed, p.budget - p.reserved);
            checkTime();
            return {true, best, route, states};
        } catch (const Interrupted&) {
            // Neither timeouts nor mask exhaustion supply a proof.
            return {false, best, route, states};
        }
    }
};
} // namespace

Refinement Problem::shorten(const std::vector<int>& selected, int jumps, double seconds) const {
    return Search(*this, -1, seconds).shorten(selected, jumps);
}

Result Problem::exact(Amount floor, double seconds) const {
    if (floor < -1 || floor > (Amount{1} << 62))
        throw std::invalid_argument("invalid reward floor");
    return Search(*this, floor, seconds).run();
}
} // namespace courier
