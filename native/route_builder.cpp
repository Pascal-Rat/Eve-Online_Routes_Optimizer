#include "indexed_route_problem.hpp"
#include <cmath>
#include <limits>
#include <numeric>
#include <random>
#include <utility>

namespace courier {
namespace {
// These choices affect only the starting route for exact search.
// Alternate short local repairs with rebuilding from mandatory visits.
constexpr std::size_t repairsPerRestart = 128;
constexpr std::size_t maxRemovedPickups = 9;
constexpr double repairBestProbability = 0.05;
constexpr double acceptWorseProbability = 0.17;
// Small exponents preserve reward order. Larger ones let lower rewards go first.
constexpr std::array priorityExponents{0.2, 0.5, 0.95, 1.4};
constexpr double priorityOffset = 0.15;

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

    double randomFraction() { return rng() / (double(std::mt19937::max()) + 1.0); }
    int legJumps(int from, int to) const { return to < 0 ? 0 : problem.distance[from][to]; }
    VisitSequence mandatoryVisits() const {
        VisitSequence route;
        for (int i = 0; i < problem.mandatoryCount; ++i) {
            auto kind = problem.tasks[i].kind;
            if (kind == TaskKind::Waypoint) {
                continue;
            }
            if (kind == TaskKind::Accepted) {
                route.push_back(1 + i);
            }
            route.push_back(-1 - i);
        }
        for (int i = 0; i < problem.mandatoryCount; ++i) {
            if (problem.tasks[i].kind == TaskKind::Waypoint) {
                route.push_back(1 + i);
            }
        }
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
            if (elapsed > problem.horizonSeconds) {
                return false;
            }
            if (job.kind == TaskKind::Waypoint) {
                continue;
            }
            if (code > 0) {
                if (elapsed > job.latestPickup || job.volume > problem.cargoCapacity - load ||
                    count >= problem.parcelLimit) {
                    return false;
                }
                if (job.kind == TaskKind::Optional) {
                    if (problem.rollingCollateral) {
                        if (job.collateral > problem.collateralBudget - locked) {
                            return false;
                        }
                        locked += job.collateral;
                    } else {
                        if (job.collateral > availableCollateral) {
                            return false;
                        }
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
                if (age + problem.serviceSeconds > job.deliveryLimit) {
                    return false;
                }
                load -= job.volume;
                if (problem.rollingCollateral) {
                    locked -= job.collateral;
                }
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
        if (cost != bestCost) {
            return cost < bestCost;
        }
        if (span != bestSpan) {
            return span < bestSpan;
        }
        // Break exact ties with a fair coin.
        return randomFraction() < 0.5;
    }

    bool tryInsertContract(RouteCandidate& current, int index) {
        const auto& job = problem.tasks[index];
        Amount spareSeconds =
            problem.horizonSeconds - current.duration - 2LL * problem.serviceSeconds;
        if (spareSeconds < 0 || present[index] ||
            (!problem.rollingCollateral && job.collateral > availableCollateral)) {
            return false;
        }
        int jumpBudget = int(spareSeconds / problem.secondsPerJump);
        // Keep the cheapest pickup since the last capacity conflict. At each gap
        // compare delivering that pickup with doing both actions here.
        constexpr int none = std::numeric_limits<int>::max();
        int pickupCost = none, earlierPickup = 0, bestCost = none, bestPickup = 0, bestDelivery = 0;

        for (int gap = 0; gap < int(insertionPoints.size()); ++gap) {
            const auto& [from, to, load, locked, elapsed, count] = insertionPoints[gap];
            if (job.volume > problem.cargoCapacity - load || count >= problem.parcelLimit ||
                (problem.rollingCollateral && job.collateral > problem.collateralBudget - locked)) {
                // An earlier pickup cannot stay on board across this gap.
                pickupCost = none;
                continue;
            }
            int direct = legJumps(from, to);
            if (pickupCost != none) {
                int cost =
                    pickupCost + legJumps(from, job.delivery) + legJumps(job.delivery, to) - direct;
                if (preferInsertion(cost, gap - earlierPickup, bestCost,
                                    bestDelivery - bestPickup)) {
                    bestPickup = earlierPickup;
                    bestDelivery = gap;
                    bestCost = cost;
                }
            }
            int approach = legJumps(from, job.pickup);
            if (elapsed + Amount(approach) * problem.secondsPerJump > job.latestPickup) {
                continue;
            }
            int pairedCost =
                approach + legJumps(job.pickup, job.delivery) + legJumps(job.delivery, to) - direct;
            if (preferInsertion(pairedCost, 0, bestCost, bestDelivery - bestPickup)) {
                bestPickup = bestDelivery = gap;
                bestCost = pairedCost;
            }
            int detour = approach + legJumps(job.pickup, to) - direct;
            if (detour <= pickupCost) {
                earlierPickup = gap;
                pickupCost = detour;
            }
        }
        if (bestCost == none || bestCost > jumpBudget) {
            return false;
        }
        auto& route = current.route;
        route.insert(route.begin() + bestDelivery, -1 - index);
        route.insert(route.begin() + bestPickup, 1 + index);
        if (evaluateRoute(current)) {
            return true;
        }
        // An insertion can delay another delivery past its deadline.
        route.erase(route.begin() + bestPickup);
        route.erase(route.begin() + bestDelivery);
        evaluateRoute(current);
        return false;
    }

    RouteCandidate insertRankedContracts(VisitSequence route, const std::vector<int>& order) {
        RouteCandidate candidate{std::move(route)};
        if (!evaluateRoute(candidate)) {
            return {};
        }
        for (int index : order) {
            tryInsertContract(candidate, index);
            if (Clock::now() >= deadline) {
                break;
            }
        }
        if (candidate.isBetterThan(bestCandidate)) {
            bestCandidate = candidate;
        }
        return candidate;
    }

    VisitSequence removeContracts(VisitSequence route) {
        std::vector<int> choices;
        for (int code : route) {
            if (code > problem.mandatoryCount) {
                choices.push_back(code);
            }
        }
        if (choices.empty()) {
            return route;
        }
        const std::size_t removalCount = 1 + rng() % std::min(maxRemovedPickups, choices.size());
        if (rng() % 2 != 0) {
            // Reinsert neighboring pickups together to move a whole stop.
            auto first = rng() % (choices.size() - removalCount + 1);
            choices.erase(choices.begin(), choices.begin() + std::ptrdiff_t(first));
        } else {
            std::shuffle(choices.begin(), choices.end(), rng);
        }
        choices.resize(removalCount);
        std::fill(present.begin(), present.end(), false);
        for (int code : choices) {
            present[code - 1] = true;
        }
        std::erase_if(route, [&](int code) { return present[std::abs(code) - 1]; });
        return route;
    }

    VisitSequence repairSeed(const RouteCandidate& current, bool restart) {
        if (restart) {
            return mandatoryVisits();
        }
        // Sometimes return to the best solution after exploring a weaker one.
        return removeContracts(randomFraction() < repairBestProbability ? bestCandidate.route
                                                                        : current.route);
    }

    void rankForRepair(std::vector<int>& order, const std::vector<bool>& preferred,
                       std::vector<double>& priorities) {
        const double exponent = priorityExponents[rng() % priorityExponents.size()];
        for (int index : order) {
            double factor = std::pow(priorityOffset + randomFraction(), exponent);
            priorities[index] = problem.tasks[index].reward * factor;
        }
        // Try the wallet proposal first. Other jobs can still fill leftover capacity.
        std::sort(order.begin(), order.end(), [&](int left, int right) {
            if (preferred[left] != preferred[right]) {
                return bool(preferred[left]);
            }
            return priorities[left] > priorities[right];
        });
    }

    std::optional<VisitSequence> bestRoute() const {
        if (bestCandidate.reward < 0) {
            return std::nullopt;
        }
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
        if (check != order) {
            throw std::invalid_argument("invalid ranking");
        }
        insertRankedContracts(mandatoryVisits(), ranked);
        if (Clock::now() < deadline) {
            insertRankedContracts(mandatoryVisits(), order);
        }
        auto rewardPerCollateral = [&](int index) {
            const auto& job = problem.tasks[index];
            return double(job.reward) / std::max<Amount>(1, job.collateral);
        };
        std::stable_sort(order.begin(), order.end(), [&](int i, int j) {
            return rewardPerCollateral(i) > rewardPerCollateral(j);
        });
        if (Clock::now() < deadline) {
            insertRankedContracts(mandatoryVisits(), order);
        }
        return bestRoute();
    }

    std::optional<VisitSequence> improveRoute(const VisitSequence& seed,
                                              const std::vector<int>& preferred, Amount ceiling) {
        std::vector<bool> focus(problem.tasks.size());
        for (int i : preferred) {
            if (i < problem.mandatoryCount || i >= int(problem.tasks.size())) {
                throw std::invalid_argument("invalid proposal");
            }
            focus[i] = true;
        }
        auto order = optionalTaskIndices();
        std::vector<double> priorities(problem.tasks.size());
        RouteCandidate current = insertRankedContracts(seed, {});
        // Scale the patience limit with the number of job/system combinations.
        const auto restartLimit = problem.tasks.size() * problem.distance.size();
        std::size_t lastImprovement = 0;
        for (std::size_t iteration = 0; bestCandidate.reward < ceiling && Clock::now() < deadline;
             ++iteration) {
            if ((iteration - lastImprovement) / repairsPerRestart >= restartLimit) {
                break;
            }

            bool restart = iteration % repairsPerRestart == 0 || current.reward < 0;
            auto route = repairSeed(current, restart);
            rankForRepair(order, focus, priorities);
            Amount previousBest = bestCandidate.reward;
            auto trial = insertRankedContracts(std::move(route), order);
            if (bestCandidate.reward > previousBest) {
                lastImprovement = iteration;
            }

            // Escape local optima without losing the best route found so far.
            if (restart || !current.isBetterThan(trial) ||
                randomFraction() < acceptWorseProbability) {
                current = std::move(trial);
            }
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
    enum class Stage : std::uint8_t { Pending, OnBoard, Done };
    std::vector<Stage> stage(tasks.size(), Stage::Pending);
    for (int index = 0; index < mandatoryCount; ++index) {
        if (tasks[index].kind == TaskKind::Aboard) {
            stage[index] = Stage::OnBoard;
        }
    }
    for (int code : seed) {
        if (!code || code < -int(tasks.size()) || code > int(tasks.size())) {
            throw std::invalid_argument("invalid visit");
        }
        int index = std::abs(code) - 1;
        Stage expected = code > 0 ? Stage::Pending : Stage::OnBoard;
        if (stage[index] != expected) {
            throw std::invalid_argument("invalid visit order");
        }
        bool complete = code < 0 || tasks[index].kind == TaskKind::Waypoint;
        stage[index] = complete ? Stage::Done : Stage::OnBoard;
    }
    for (int index = 0; index < int(stage.size()); ++index) {
        if (stage[index] == Stage::OnBoard ||
            (index < mandatoryCount && stage[index] != Stage::Done)) {
            throw std::invalid_argument("incomplete seed");
        }
    }
    return RouteBuilder(*this, randomSeed, seconds).improveRoute(seed, preferred, ceiling);
}
} // namespace courier
