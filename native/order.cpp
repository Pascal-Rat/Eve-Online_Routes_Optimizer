#include "order.hpp"

namespace courier {
void Arrivals::reset(int tasks) {
    // Two 28-bit sets and eight bits for the system. A larger state bypasses
    // this optimization; no lossy key can discard a possible route.
    enabled = tasks <= 28;
    ++query;
    collisions = 0;
    if (enabled && table.empty()) table.resize(1u << bits);
}

bool Arrivals::dominates(int system, std::uint64_t waiting, std::uint64_t aboard, int jumps) {
    if (!enabled || system >= 256) return false;
    const auto key = ((waiting << 28 | aboard) << 8) | system;
    auto& entry = table[(key * 11400714819323198485ull) >> (64 - bits)];
    if (entry.query == query) {
        if (entry.key == key) {
            if (entry.jumps <= jumps) return true;
        } else {
            ++collisions;
        }
    }
    entry = {key, query, jumps};
    // Grow only when a single manifest repeatedly evicts useful states.
    if (collisions >= table.size() && bits < 20) {
        bits += 2;
        table.resize(1u << bits);
        collisions = 0;
    }
    return false;
}

void Tasks::reset(int count) {
    words.assign((count + 63) / 64, 0);
    size = 0;
}

void Tasks::toggle(int i) {
    auto& word = words[i / 64];
    auto bit = std::uint64_t{1} << (i % 64);
    size += (word & bit) ? -1 : 1;
    word ^= bit;
}

int Tasks::next(int start) const {
    for (int i = start / 64; i < int(words.size()); ++i) {
        auto bits = words[i] & (~std::uint64_t{0} << (start % 64));
        if (bits) return 64 * i + std::countr_zero(bits);
        start = 0;
    }
    return -1;
}

bool StopOrder::reachable(const Frame& at) const {
    int room = jumpLimit - at.jumps;
    if (!crossings.empty()) {
        return crossings.fits(at.here, room, [&](auto add) {
            for (int i = waiting.next(0); i >= 0; i = waiting.next(i + 1))
                add(manifest[i], false);
            for (int i = aboard.next(0); i >= 0; i = aboard.next(i + 1))
                add(manifest[i], true);
        });
    }
    // With many distinct endpoints, check direct legs and dedicated heavy trips.
    const auto& from = p.distance[at.here];
    Amount returns = 0;
    auto heavy = [&](const Job& j) {
        return p.symmetric && j.delivery == p.finish && j.volume > p.capacity / 2;
    };
    for (int i = waiting.next(0); i >= 0; i = waiting.next(i + 1)) {
        const auto& j = job(i);
        if (from[j.pickup] + p.distance[j.pickup][j.delivery] + p.home(j.delivery) > room)
            return false;
        if (heavy(j)) returns += 2LL * p.home(j.pickup);
    }
    bool carryingHeavy = false;
    for (int i = aboard.next(0); i >= 0; i = aboard.next(i + 1)) {
        const auto& j = job(i);
        if (from[j.delivery] + p.home(j.delivery) > room) return false;
        carryingHeavy |= heavy(j);
    }
    return returns + (carryingHeavy ? p.home(at.here) : -p.home(at.here)) <= room;
}

bool StopOrder::enter(Frame& at) {
    if (++states % 4096 == 0 && Clock::now() >= end) throw Interrupted{};
    if (at.jumps > jumpLimit) return false;
    if (!waiting.count() && !aboard.count()) return p.home(at.here) <= jumpLimit - at.jumps;
    // Relative deadlines require parcel ages, which the packed key doesn't store.
    if ((!aboard.count() || !p.relativeWindows) &&
        arrivals.dominates(at.here, waiting.first(), aboard.first(), at.jumps))
        return false;
    if (!timed) {
        // With no deadlines, unloading here immediately can only free capacity.
        for (int i = aboard.next(0); i >= 0; i = aboard.next(i + 1))
            if (job(i).delivery == at.here) {
                at.cursor = i;
                return true;
            }
    }
    return reachable(at);
}

bool StopOrder::advance(Frame& at, Frame& next) {
    int n = int(manifest.size());
    const auto& from = p.distance[at.here];
    if (at.cursor < n) {
        int i = aboard.next(at.cursor);
        if (i >= 0) {
            const auto& j = job(i);
            int travel = from[j.delivery];
            if (travel > jumpLimit - at.jumps) return false;
            Amount finish = at.elapsed + Amount(travel) * p.jump + p.service;
            Amount due = p.acceptedAtPickup(j) ? accepted[i] + j.due : j.due;
            if (finish > due) return false;
            at.cursor = !timed && j.delivery == at.here ? 2 * n : i + 1;
            at.action = -1 - i;
            next = {j.delivery, at.jumps + travel, finish, at.load - j.volume,
                    at.locked - (p.rolling ? j.collateral : 0)};
            return true;
        }
        at.cursor = n;
    }
    for (int i = waiting.next(at.cursor - n); i >= 0; i = waiting.next(i + 1)) {
        const auto& j = job(i);
        bool marker = j.kind == Kind::Waypoint;
        if (!marker && (aboard.count() >= p.parcels || j.volume > p.capacity - at.load)) continue;
        Amount funds = p.acceptedAtPickup(j) ? j.collateral : 0;
        if (funds > p.budget - at.locked) continue;
        int travel = from[j.pickup];
        if (travel > jumpLimit - at.jumps) return false;
        Amount arrival = at.elapsed + Amount(travel) * p.jump;
        if (arrival > j.lastPickup) return false;
        accepted[i] = arrival;
        at.cursor = n + i + 1;
        at.action = 1 + i;
        next = {j.pickup, at.jumps + travel, arrival + (marker ? 0 : p.service), at.load + j.volume,
                at.locked + funds};
        return true;
    }
    return false;
}

// The same transition undoes the last step when backtracking.
void StopOrder::toggle(int action) {
    int i = std::abs(action) - 1;
    if (action > 0) waiting.toggle(i);
    if (job(i).kind != Kind::Waypoint) aboard.toggle(i);
}

bool StopOrder::fits(std::span<const int> jobs, int maxJumps) {
    manifest = jobs;
    jumpLimit = maxJumps;
    int count = int(jobs.size());
    arrivals.reset(count);
    waiting.reset(count);
    aboard.reset(count);
    accepted.resize(count);
    stack.resize(2 * count + 1);
    timed = false;
    for (int i = 0; i < count; ++i) {
        const auto& j = job(i);
        (j.kind == Kind::Aboard ? aboard : waiting).toggle(i);
        timed |= j.lastPickup < p.horizon || j.due < p.horizon;
    }
    // A heap-backed stack also handles manifests with thousands of actions.
    stack[0] = {0, 0, 0, p.initialLoad, p.reserved};
    int depth = 0;
    bool entering = true;
    while (depth >= 0) {
        auto& at = stack[depth];
        if (!entering || enter(at)) {
            if (!waiting.count() && !aboard.count()) {
                jumpsUsed = at.jumps + p.home(at.here);
                route.clear();
                for (int k = 0; k < depth; ++k) {
                    int action = stack[k].action;
                    int code = manifest[std::abs(action) - 1] + 1;
                    route.push_back(action < 0 ? -code : code);
                }
                return true;
            }
            if (advance(at, stack[depth + 1])) {
                toggle(at.action);
                ++depth;
                entering = true;
                continue;
            }
        }
        --depth;
        if (depth >= 0) toggle(stack[depth].action);
        entering = false;
    }
    return false;
}
} // namespace courier
