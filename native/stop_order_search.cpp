#include "stop_order_search.hpp"
#include <numeric>

namespace courier {
void ArrivalCache::startManifest(int taskCount) {
    // Two 28-bit sets and eight bits for the system. A larger state bypasses
    // this optimization so distinct states can never share a key.
    enabled = taskCount <= 28;
    ++query;
    collisions = 0;
    if (enabled && table.empty()) table.resize(1u << bits);
}

bool ArrivalCache::seenAtNoGreaterCost(int system, std::uint64_t waiting, std::uint64_t onBoard,
                                       int jumps) {
    if (!enabled || system >= 256) return false;
    const auto key = ((waiting << 28 | onBoard) << 8) | system;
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

void TaskSet::reset(int count) {
    words.assign((count + 63) / 64, 0);
    size = 0;
}

void TaskSet::flip(int i) {
    auto& word = words[i / 64];
    auto bit = std::uint64_t{1} << (i % 64);
    size += (word & bit) ? -1 : 1;
    word ^= bit;
}

int TaskSet::nextSetBit(int start) const {
    for (int i = start / 64; i < int(words.size()); ++i) {
        auto bits = words[i] & (~std::uint64_t{0} << (start % 64));
        if (bits) return 64 * i + std::countr_zero(bits);
        start = 0;
    }
    return -1;
}

bool StopOrderSearch::canReachRemainingStops(const StopState& current) const {
    int remainingJumps = jumpLimit - current.jumps;
    if (!crossings.empty()) {
        return crossings.canFitJumpBudget(current.system, remainingJumps, [&](auto add) {
            waiting.forEach([&](int i) { add(manifest[i], false); });
            onBoard.forEach([&](int i) { add(manifest[i], true); });
        });
    }
    // A parcel larger than half the hold needs a separate trip to the finish.
    const auto& from = problem.distance[current.system];
    Amount returnJumps = 0;
    auto needsDedicatedReturn = [&](const RouteTask& task) {
        return problem.symmetric && task.delivery == problem.finishSystem &&
               task.volume > problem.cargoCapacity / 2;
    };
    for (int i = waiting.nextSetBit(0); i >= 0; i = waiting.nextSetBit(i + 1)) {
        const auto& task = taskAt(i);
        if (from[task.pickup] + problem.distance[task.pickup][task.delivery] +
                problem.jumpsToFinish(task.delivery) >
            remainingJumps)
            return false;
        if (needsDedicatedReturn(task)) returnJumps += 2LL * problem.jumpsToFinish(task.pickup);
    }
    bool carryingDedicatedLoad = false;
    for (int i = onBoard.nextSetBit(0); i >= 0; i = onBoard.nextSetBit(i + 1)) {
        const auto& task = taskAt(i);
        if (from[task.delivery] + problem.jumpsToFinish(task.delivery) > remainingJumps)
            return false;
        carryingDedicatedLoad |= needsDedicatedReturn(task);
    }
    return returnJumps + (carryingDedicatedLoad ? problem.jumpsToFinish(current.system)
                                                : -problem.jumpsToFinish(current.system)) <=
           remainingJumps;
}

bool StopOrderSearch::prepareVisitChoices(StopState& current) {
    if (++states % 4096 == 0 && Clock::now() >= deadline) throw SearchTimeout{};
    if (current.jumps > jumpLimit) return false;
    if (!waiting.count() && !onBoard.count())
        return problem.jumpsToFinish(current.system) <= jumpLimit - current.jumps;
    // Relative deadlines require parcel ages, which the packed key doesn't store.
    if ((!onBoard.count() || !problem.hasRelativeDeadlines) &&
        arrivals.seenAtNoGreaterCost(current.system, waiting.firstWord(), onBoard.firstWord(),
                                     current.jumps))
        return false;
    if (!hasDeadlines) {
        // With no deadlines, unloading here immediately can only free capacity.
        for (int i = onBoard.nextSetBit(0); i >= 0; i = onBoard.nextSetBit(i + 1))
            if (taskAt(i).delivery == current.system) {
                current.nextAction = i;
                return true;
            }
    }
    return canReachRemainingStops(current);
}

bool StopOrderSearch::tryNextVisit(StopState& current, StopState& next) {
    int n = int(manifest.size());
    const auto& from = problem.distance[current.system];
    if (current.nextAction < n) {
        int i = onBoard.nextSetBit(current.nextAction);
        if (i >= 0) {
            const auto& task = taskAt(i);
            int travel = from[task.delivery];
            if (travel > jumpLimit - current.jumps) return false;
            Amount deliveryTime =
                current.elapsed + Amount(travel) * problem.secondsPerJump + problem.serviceSeconds;
            Amount due = problem.requiresAcceptanceAtPickup(task)
                             ? pickupTimes[i] + task.deliveryLimit
                             : task.deliveryLimit;
            if (deliveryTime > due) return false;
            current.nextAction = !hasDeadlines && task.delivery == current.system ? 2 * n : i + 1;
            current.chosenAction = -1 - i;
            next = {task.delivery, current.jumps + travel, deliveryTime, current.load - task.volume,
                    current.locked - (problem.rollingCollateral ? task.collateral : 0)};
            return true;
        }
        current.nextAction = n;
    }
    for (int i = waiting.nextSetBit(current.nextAction - n); i >= 0;
         i = waiting.nextSetBit(i + 1)) {
        const auto& task = taskAt(i);
        bool isWaypoint = task.kind == TaskKind::Waypoint;
        if (!isWaypoint && (onBoard.count() >= problem.parcelLimit ||
                            task.volume > problem.cargoCapacity - current.load))
            continue;
        Amount funds = problem.requiresAcceptanceAtPickup(task) ? task.collateral : 0;
        if (funds > problem.collateralBudget - current.locked) continue;
        int travel = from[task.pickup];
        if (travel > jumpLimit - current.jumps) return false;
        Amount arrival = current.elapsed + Amount(travel) * problem.secondsPerJump;
        if (arrival > task.latestPickup) return false;
        pickupTimes[i] = arrival;
        current.nextAction = n + i + 1;
        current.chosenAction = 1 + i;
        next = {task.pickup, current.jumps + travel,
                arrival + (isWaypoint ? 0 : problem.serviceSeconds), current.load + task.volume,
                current.locked + funds};
        return true;
    }
    return false;
}

// The same transition undoes the last step when backtracking.
void StopOrderSearch::applyOrUndoVisit(int chosenAction) {
    int i = std::abs(chosenAction) - 1;
    if (chosenAction > 0) waiting.flip(i);
    if (taskAt(i).kind != TaskKind::Waypoint) onBoard.flip(i);
}

bool StopOrderSearch::findFeasibleOrder(std::span<const int> tasks, int maxJumps) {
    manifest = tasks;
    jumpLimit = maxJumps;
    int count = int(tasks.size());
    arrivals.startManifest(count);
    waiting.reset(count);
    onBoard.reset(count);
    pickupTimes.resize(count);
    stack.resize(2 * count + 1);
    hasDeadlines = false;
    for (int i = 0; i < count; ++i) {
        const auto& task = taskAt(i);
        (task.kind == TaskKind::Aboard ? onBoard : waiting).flip(i);
        hasDeadlines |= task.latestPickup < problem.horizonSeconds ||
                        task.deliveryLimit < problem.horizonSeconds;
    }
    // A heap-backed stack also handles manifests with thousands of actions.
    stack[0] = {0, 0, 0, problem.initialLoad, problem.reservedCollateral};
    int depth = 0;
    bool enteringState = true;
    while (depth >= 0) {
        auto& current = stack[depth];
        if (!enteringState || prepareVisitChoices(current)) {
            if (!waiting.count() && !onBoard.count()) {
                routeJumps = current.jumps + problem.jumpsToFinish(current.system);
                route.clear();
                for (int k = 0; k < depth; ++k) {
                    int chosenAction = stack[k].chosenAction;
                    int code = manifest[std::abs(chosenAction) - 1] + 1;
                    route.push_back(chosenAction < 0 ? -code : code);
                }
                return true;
            }
            if (tryNextVisit(current, stack[depth + 1])) {
                applyOrUndoVisit(current.chosenAction);
                ++depth;
                enteringState = true;
                continue;
            }
        }
        --depth;
        if (depth >= 0) applyOrUndoVisit(stack[depth].chosenAction);
        enteringState = false;
    }
    return false;
}

// Shorten the verified route without changing which contracts it serves.
RouteRefinement IndexedRouteProblem::minimizeManifestJumps(const std::vector<int>& selected,
                                                           int jumps, double seconds) const {
    auto deadline = searchDeadline(seconds);
    std::vector<int> manifest(mandatoryCount);
    std::iota(manifest.begin(), manifest.end(), 0);
    int previous = mandatoryCount - 1;
    for (int index : selected) {
        if (index <= previous || index >= int(tasks.size()))
            throw std::invalid_argument("invalid fixed job selection");
        manifest.push_back(index);
        previous = index;
    }

    CrossingLowerBound crossings(*this, deadline);
    StopOrderSearch order(*this, deadline, crossings);
    int limit = jumpBudget(int(manifest.size()));
    std::optional<VisitSequence> shorter;
    try {
        while (jumps > 0) {
            if (Clock::now() >= deadline) return {false, shorter};
            if (limit < 0 || !order.findFeasibleOrder(manifest, std::min(limit, jumps - 1))) break;
            shorter = order.route;
            jumps = order.routeJumps;
        }
        return {true, shorter};
    } catch (const SearchTimeout&) {
        return {false, shorter};
    }
}
} // namespace courier
