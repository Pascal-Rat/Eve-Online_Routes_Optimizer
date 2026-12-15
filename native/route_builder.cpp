#include "indexed_route_problem.hpp"
#include <cmath>
#include <numeric>
#include <random>
#include <utility>

namespace courier {
namespace {
struct InsertionPoint {
    int from, to;
    Amount load, locked, elapsed;
    int count;
};
struct RouteCandidate {
    VisitSequence route;
    Amount reward = -1;
    Amount duration = 0;
    bool isBetterThan(const RouteCandidate& other) const {
        return reward > other.reward || (reward == other.reward && duration < other.duration);
    }
};

// Construction and repair share one insertion scan. Rebuild the schedule only after
// accepting a pair of slots, and reuse storage across thousands of local moves.
class RouteBuilder {
    const IndexedRouteProblem& problem;
    const Clock::time_point deadline;
    std::mt19937 rng;
    std::vector<InsertionPoint> insertionPoints;
    std::vector<Amount> pickupTimes;
    std::vector<bool> present;
    Amount availableCollateral = 0;
    RouteCandidate bestCandidate;

    double randomFraction() { return rng() / 4294967296.0; }
    int legJumps(int a, int b) const { return b < 0 ? 0 : problem.distance[a][b]; }
    VisitSequence mandatoryVisits() const {
        VisitSequence route;
        for (int i = 0; i < problem.mandatoryCount; ++i) {
            auto kind = problem.tasks[i].kind;
            if (kind == TaskKind::Waypoint) continue;
            if (kind == TaskKind::Accepted) route.push_back(1 + i);
            route.push_back(-1 - i);
        }
        for (int i = 0; i < problem.mandatoryCount; ++i)
            if (problem.tasks[i].kind == TaskKind::Waypoint) route.push_back(1 + i);
        return route;
    }

    bool evaluateRoute(RouteCandidate& candidate) {
        int here = 0, count = problem.initialParcelCount;
        Amount elapsed = 0, load = problem.initialLoad, locked = problem.reservedCollateral;
        availableCollateral = problem.collateralBudget - problem.reservedCollateral;
        candidate.reward = problem.committedReward;
        insertionPoints.clear();
        std::fill(present.begin(), present.end(), false);
        for (int code : candidate.route) {
            int i = std::abs(code) - 1;
            const auto& job = problem.tasks[i];
            int there = code > 0 ? job.pickup : job.delivery;
            insertionPoints.push_back({here, there, load, locked, elapsed, count});
            elapsed += Amount(legJumps(here, there)) * problem.secondsPerJump;
            here = there;
            if (elapsed > problem.horizonSeconds) return false;
            if (job.kind == TaskKind::Waypoint) continue;
            if (code > 0) {
                if (elapsed > job.latestPickup || job.volume > problem.cargoCapacity - load ||
                    count >= problem.parcelLimit)
                    return false;
                if (job.kind == TaskKind::Optional) {
                    if (problem.rollingCollateral) {
                        if (job.collateral > problem.collateralBudget - locked) return false;
                        locked += job.collateral;
                    } else {
                        if (job.collateral > availableCollateral) return false;
                        availableCollateral -= job.collateral;
                    }
                    candidate.reward += job.reward;
                    present[i] = true;
                }
                pickupTimes[i] = elapsed;
                load += job.volume;
                ++count;
            } else {
                Amount age =
                    problem.requiresAcceptanceAtPickup(job) ? elapsed - pickupTimes[i] : elapsed;
                if (age + problem.serviceSeconds > job.deliveryLimit) return false;
                load -= job.volume;
                if (problem.rollingCollateral) locked -= job.collateral;
                --count;
            }
            elapsed += problem.serviceSeconds;
        }
        insertionPoints.push_back({here, problem.finishSystem, load, locked, elapsed, count});
        candidate.duration = elapsed + Amount(problem.jumpsToFinish(here)) * problem.secondsPerJump;
        return candidate.duration <= problem.horizonSeconds;
    }

    // For equal detours, free the hold sooner. Random ties diversify repair.
    bool preferInsertion(int cost, int span, int bestCost, int bestSpan) {
        if (cost != bestCost) return cost < bestCost;
        if (span != bestSpan) return span < bestSpan;
        return randomFraction() < 0.5;
    }

    bool tryInsertContract(RouteCandidate& current, int index) {
        const auto& job = problem.tasks[index];
        Amount spare = problem.horizonSeconds - current.duration - 2LL * problem.serviceSeconds;
        if (spare < 0 || present[index] ||
            (!problem.rollingCollateral && job.collateral > availableCollateral))
            return false;
        int limit = int(spare / problem.secondsPerJump);
        // Any single detour has at most three legs, each bounded by the validated metric.
        constexpr int none = 4000000;
        int pickupCost = none, pickup = 0, bestCost = none, first = 0, last = 0;
        int a = job.pickup, b = job.delivery;
        for (int i = 0; i < int(insertionPoints.size()); ++i) {
            const auto& [left, right, load, locked, elapsed, count] = insertionPoints[i];
            if (job.volume > problem.cargoCapacity - load || count >= problem.parcelLimit ||
                (problem.rollingCollateral && job.collateral > problem.collateralBudget - locked)) {
                // An earlier pickup cannot stay on board across this gap.
                pickupCost = none;
                continue;
            }
            int direct = legJumps(left, right);
            if (pickupCost != none) {
                int cost = pickupCost + legJumps(left, b) + legJumps(b, right) - direct;
                if (preferInsertion(cost, i - pickup, bestCost, last - first)) {
                    first = pickup;
                    last = i;
                    bestCost = cost;
                }
            }
            int approach = legJumps(left, a);
            if (elapsed + Amount(approach) * problem.secondsPerJump > job.latestPickup) continue;
            int both = approach + legJumps(a, b) + legJumps(b, right) - direct;
            if (preferInsertion(both, 0, bestCost, last - first)) {
                first = last = i;
                bestCost = both;
            }
            int detour = approach + legJumps(a, right) - direct;
            if (detour <= pickupCost) {
                pickup = i;
                pickupCost = detour;
            }
        }
        if (bestCost == none || bestCost > limit) return false;
        auto& route = current.route;
        route.insert(route.begin() + last, -1 - index);
        route.insert(route.begin() + first, 1 + index);
        if (evaluateRoute(current)) return true;
        // An insertion can delay another delivery past its deadline.
        route.erase(route.begin() + first);
        route.erase(route.begin() + last);
        evaluateRoute(current);
        return false;
    }

    RouteCandidate insertRankedContracts(VisitSequence route, const std::vector<int>& order) {
        RouteCandidate candidate{std::move(route)};
        if (!evaluateRoute(candidate)) return {};
        for (int index : order) {
            tryInsertContract(candidate, index);
            if (Clock::now() >= deadline) break;
        }
        if (candidate.isBetterThan(bestCandidate)) bestCandidate = candidate;
        return candidate;
    }

    VisitSequence removeContracts(VisitSequence route) {
        std::vector<int> choices;
        for (int code : route)
            if (code > problem.mandatoryCount) choices.push_back(code);
        if (choices.empty()) return route;
        std::size_t size = 1 + rng() % std::min<size_t>(9, choices.size());
        if (rng() % 2 != 0) {
            // Reinsert neighboring pickups together to move a whole stop.
            auto first = rng() % (choices.size() - size + 1);
            choices.erase(choices.begin(), choices.begin() + std::ptrdiff_t(first));
        } else
            std::shuffle(choices.begin(), choices.end(), rng);
        choices.resize(size);
        std::fill(present.begin(), present.end(), false);
        for (int code : choices)
            present[code - 1] = true;
        std::erase_if(route, [&](int code) { return present[std::abs(code) - 1]; });
        return route;
    }

    std::optional<VisitSequence> bestRoute() const {
        if (bestCandidate.reward < 0) return std::nullopt;
        return bestCandidate.route;
    }

    std::vector<int> optionalTaskIndices() const {
        std::vector<int> order(problem.tasks.size() - problem.mandatoryCount);
        std::iota(order.begin(), order.end(), problem.mandatoryCount);
        return order;
    }

  public:
    RouteBuilder(const IndexedRouteProblem& problem, unsigned seed, double seconds)
        : problem(problem), deadline(searchDeadline(seconds)), rng(seed),
          pickupTimes(problem.tasks.size()), present(problem.tasks.size()) {}

    std::optional<VisitSequence> buildInitialRoute(const std::vector<int>& ranked) {
        auto order = optionalTaskIndices();
        auto check = ranked;
        std::sort(check.begin(), check.end());
        if (check != order) throw std::invalid_argument("invalid ranking");
        insertRankedContracts(mandatoryVisits(), ranked);
        if (Clock::now() < deadline) insertRankedContracts(mandatoryVisits(), order);
        auto rewardPerCollateral = [&](int i) {
            const RouteTask& j = problem.tasks[i];
            return double(j.reward) / std::max<Amount>(1, j.collateral);
        };
        std::stable_sort(order.begin(), order.end(), [&](int i, int j) {
            return rewardPerCollateral(i) > rewardPerCollateral(j);
        });
        if (Clock::now() < deadline) insertRankedContracts(mandatoryVisits(), order);
        return bestRoute();
    }

    std::optional<VisitSequence> improveRoute(const VisitSequence& seed,
                                              const std::vector<int>& preferred, Amount ceiling) {
        std::vector<bool> focus(problem.tasks.size());
        for (int i : preferred) {
            if (i < problem.mandatoryCount || i >= int(problem.tasks.size()))
                throw std::invalid_argument("invalid proposal");
            focus[i] = true;
        }
        auto order = optionalTaskIndices();
        std::vector<double> priorities(problem.tasks.size());
        RouteCandidate current = insertRankedContracts(seed, {});
        // Stop after one unsuccessful restart per (job, system) pair.
        std::size_t lastImprovement = 0;
        constexpr int restartInterval = 128;
        for (std::size_t iteration = 0; bestCandidate.reward < ceiling && Clock::now() < deadline;
             ++iteration) {
            if ((iteration - lastImprovement) / restartInterval >=
                problem.tasks.size() * problem.distance.size())
                break;
            bool restart = iteration % restartInterval == 0 || current.reward < 0;
            VisitSequence route =
                restart ? mandatoryVisits()
                        : removeContracts(randomFraction() < 0.05 ? bestCandidate.route
                                                                  : current.route);
            constexpr double weights[] = {0.2, 0.5, 0.95, 1.4};
            auto weight = weights[rng() % 4];
            for (int i : order)
                priorities[i] = problem.tasks[i].reward * std::pow(0.15 + randomFraction(), weight);
            bool target = !preferred.empty() && iteration % 4 != 3;
            std::sort(order.begin(), order.end(), [&](int i, int j) {
                if (target && focus[i] != focus[j]) return bool(focus[i]);
                return priorities[i] > priorities[j];
            });
            if (target && restart)
                std::shuffle(
                    order.begin(),
                    std::find_if(order.begin(), order.end(), [&](int i) { return !focus[i]; }),
                    rng);
            Amount before = bestCandidate.reward;
            auto trial = insertRankedContracts(std::move(route), order);
            if (bestCandidate.reward > before) lastImprovement = iteration;
            if (restart || !current.isBetterThan(trial) || randomFraction() < 0.17)
                current = std::move(trial);
        }
        return bestRoute();
    }
};
} // namespace

std::optional<VisitSequence> IndexedRouteProblem::buildInitialRoute(const std::vector<int>& ranked,
                                                                    double seconds) const {
    return RouteBuilder(*this, 0, seconds).buildInitialRoute(ranked);
}

std::optional<VisitSequence> IndexedRouteProblem::improveRoute(const VisitSequence& seed,
                                                               const std::vector<int>& preferred,
                                                               Amount ceiling, unsigned randomSeed,
                                                               double seconds) const {
    // The seed crosses the Python boundary. Validate every index and pair before indexing.
    std::vector<int> stage(tasks.size());
    for (int i = 0; i < mandatoryCount; ++i)
        if (tasks[i].kind == TaskKind::Aboard) stage[i] = 1;
    for (int code : seed) {
        if (!code || code < -int(tasks.size()) || code > int(tasks.size()))
            throw std::invalid_argument("invalid visit");
        int i = std::abs(code) - 1;
        if (stage[i] != (code > 0 ? 0 : 1)) throw std::invalid_argument("invalid visit order");
        stage[i] = (code < 0 || tasks[i].kind == TaskKind::Waypoint) ? 2 : 1;
    }
    for (int i = 0; i < int(stage.size()); ++i)
        if (stage[i] == 1 || (i < mandatoryCount && stage[i] != 2))
            throw std::invalid_argument("incomplete seed");
    return RouteBuilder(*this, randomSeed, seconds).improveRoute(seed, preferred, ceiling);
}
} // namespace courier
