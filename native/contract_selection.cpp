#include "stop_order_search.hpp"
#include "system_itineraries.hpp"
#include <numeric>

namespace courier {
namespace {
// A selection keeps only jobs that can still fit alongside its chosen prefix.
struct SelectionBranch {
    std::vector<int> candidates;
    Amount reward, remainingCollateral, potentialReward;
    int nextCandidate = 0;
};

// Limit the constraints passed to the optional trip flow model. Keeping
// fewer exclusions weakens that bound without changing the exact search.
constexpr std::size_t maxInfeasibleSelections = 256;

class ContractSelectionSearch {
    const IndexedRouteProblem& problem;
    Clock::time_point deadline;
    CrossingLowerBound crossings;
    StopOrderSearch stopOrder;
    std::vector<int> selectedTasks;
    Amount bestReward;
    std::optional<VisitSequence> route;
    std::uint64_t feasibilityChecks = 0;
    InfeasibleSelections infeasibleSelections;

    void checkDeadline() const {
        if (Clock::now() >= deadline) {
            throw SearchTimeout{};
        }
    }

    bool canFitSelection(int selectedCount, int minimumTaskCount) {
        if (++feasibilityChecks % 512 == 0) {
            checkDeadline();
        }
        int limit = problem.jumpBudget(minimumTaskCount);
        if (limit < 0) {
            return false;
        }
        auto tasks = std::span(selectedTasks).first(selectedCount);
        // Until the selection could win, a necessary condition is enough.
        // On large maps direct order checks also help eliminate remote jobs.
        if (selectedCount < minimumTaskCount && !crossings.empty()) {
            return crossings.canFitJumpBudget(0, limit, [&](auto add) {
                for (int i : tasks) {
                    add(i, false);
                }
            });
        }
        return stopOrder.findFeasibleOrder(tasks, limit);
    }

    // A skipped sibling on the same lane could replace this job, keeping
    // the same stops and earning at least as much. Its branch was searched
    // first. Never apply this to a job already chosen in the current branch.
    bool hasBetterSibling(std::span<const int> skipped, const RouteTask& job) const {
        return std::any_of(skipped.rbegin(), skipped.rend(), [&](int index) {
            const auto& earlier = problem.tasks[index];
            return earlier.pickup == job.pickup && earlier.delivery == job.delivery &&
                   earlier.volume <= job.volume && earlier.collateral <= job.collateral &&
                   earlier.latestPickup >= job.latestPickup &&
                   earlier.deliveryLimit >= job.deliveryLimit;
        });
    }

    // Both spans contain cumulative rewards. The current job is first in
    // the unchecked suffix. Count it exactly once and reserve service for
    // the fewest additional jobs that could beat the incumbent.
    int minimumJobsToBeat(Amount jobReward, std::span<const Amount> kept,
                          std::span<const Amount> unchecked) const {
        if (kept.back() + jobReward > bestReward) {
            auto end = std::upper_bound(kept.begin(), kept.end(), bestReward - jobReward);
            return 1 + int(end - kept.begin());
        }
        // Every survivor pays at least as much as any unchecked job.
        // Take all survivors first, then include the current job in the suffix.
        Amount shortfall = bestReward - kept.back();
        auto end =
            std::upper_bound(unchecked.begin(), unchecked.end(), unchecked.front() + shortfall);
        return int(kept.size()) - 1 + int(end - unchecked.begin());
    }

    SelectionBranch buildSelectionBranch(int selectedCount, std::span<const int> candidates,
                                         Amount reward, Amount remainingCollateral) {
        SelectionBranch result{{}, reward, remainingCollateral, reward};
        std::vector<Amount> rewardPrefix;
        rewardPrefix.reserve(candidates.size() + 1);
        rewardPrefix.push_back(reward);
        for (int taskIndex : candidates) {
            rewardPrefix.push_back(rewardPrefix.back() + problem.tasks[taskIndex].reward);
        }
        // A winning completion can use earlier survivors, never a job
        // already ruled out here. Both lists remain in descending reward order.
        std::vector<Amount> keptPrefix{reward};
        keptPrefix.reserve(candidates.size() + 1);
        for (int position = 0; position < int(candidates.size()); ++position) {
            // The kept prefix plus the entire unchecked suffix overestimates
            // every completion, even if the remaining jobs are mutually exclusive.
            if (result.potentialReward + (rewardPrefix.back() - rewardPrefix[position]) <=
                bestReward) {
                break;
            }
            int taskIndex = candidates[position];
            const auto& job = problem.tasks[taskIndex];
            if (!problem.rollingCollateral && job.collateral > remainingCollateral) {
                continue;
            }
            int jobsNeeded = minimumJobsToBeat(job.reward, keptPrefix,
                                               std::span(rewardPrefix).subspan(position));
            selectedTasks[selectedCount] = taskIndex;
            if (!canFitSelection(selectedCount + 1, selectedCount + jobsNeeded)) {
                // A failed full manifest rules out every superset. A partial
                // test reserved time for future jobs, so its failure cannot.
                if (jobsNeeded == 1 && infeasibleSelections.size() < maxInfeasibleSelections) {
                    infeasibleSelections.emplace_back(selectedTasks.begin() +
                                                          problem.mandatoryCount,
                                                      selectedTasks.begin() + selectedCount + 1);
                }
                continue;
            }
            if (reward + job.reward > bestReward) {
                bestReward = reward + job.reward;
                route = stopOrder.route;
            }
            result.candidates.push_back(taskIndex);
            result.potentialReward += job.reward;
            keptPrefix.push_back(result.potentialReward);
        }
        return result;
    }

    void exploreSelections() {
        std::vector<int> candidates(problem.tasks.size() - problem.mandatoryCount);
        std::iota(candidates.begin(), candidates.end(), problem.mandatoryCount);
        std::vector<SelectionBranch> stack;
        stack.push_back(
            buildSelectionBranch(problem.mandatoryCount, candidates, problem.committedReward,
                                 problem.collateralBudget - problem.reservedCollateral));
        while (!stack.empty()) {
            auto& current = stack.back();
            if (current.potentialReward <= bestReward ||
                current.nextCandidate == int(current.candidates.size())) {
                stack.pop_back();
                continue;
            }
            int position = current.nextCandidate++;
            int taskIndex = current.candidates[position];
            const auto& job = problem.tasks[taskIndex];
            current.potentialReward -= job.reward;
            if (position % 512 == 511) {
                checkDeadline();
            }
            if (hasBetterSibling(std::span(current.candidates).first(position), job)) {
                continue;
            }
            int selectedCount = problem.mandatoryCount + int(stack.size());
            selectedTasks[selectedCount - 1] = taskIndex;
            stack.push_back(buildSelectionBranch(
                selectedCount, std::span(current.candidates).subspan(current.nextCandidate),
                current.reward + job.reward,
                current.remainingCollateral - (problem.rollingCollateral ? 0 : job.collateral)));
        }
    }

  public:
    ContractSelectionSearch(const IndexedRouteProblem& problem, Amount rewardFloor,
                            Clock::time_point deadline)
        : problem(problem), deadline(deadline), crossings(problem, deadline),
          stopOrder(problem, deadline, crossings), selectedTasks(problem.tasks.size()),
          bestReward(rewardFloor) {
        std::iota(selectedTasks.begin(), selectedTasks.begin() + problem.mandatoryCount, 0);
    }

    ExactSearchResult maximizeReward(Skip fallback) {
        try {
            checkDeadline();
            if (bestReward < 0) {
                if (!canFitSelection(problem.mandatoryCount, problem.mandatoryCount)) {
                    return {RewardSearchResult{true, -1, std::nullopt, stopOrder.states},
                            InfeasibleSelections{}, ExactStrategy::ContractSelection,
                            fallback.reason};
                }
                bestReward = problem.committedReward;
                route = stopOrder.route;
            }
            exploreSelections();
            checkDeadline();
            return {RewardSearchResult{true, bestReward, std::move(route), stopOrder.states},
                    InfeasibleSelections{}, ExactStrategy::ContractSelection, fallback.reason};
        } catch (const SearchTimeout&) {
            return {RewardSearchResult{false, bestReward, std::move(route), stopOrder.states},
                    std::move(infeasibleSelections), ExactStrategy::ContractSelection,
                    fallback.reason};
        }
    }
};
} // namespace

ExactSearchResult IndexedRouteProblem::maximizeReward(Amount rewardFloor, double seconds,
                                                      int workers) const {
    if (rewardFloor < -1 || rewardFloor > (Amount{1} << 62)) {
        throw std::invalid_argument("invalid reward floor");
    }
    auto deadline = searchDeadline(seconds);
    auto attempt = searchSystemItineraries(*this, rewardFloor, deadline, workers);
    if (auto* result = std::get_if<RewardSearchResult>(&attempt)) {
        return {std::move(*result), InfeasibleSelections{}, ExactStrategy::SystemVisits, {}};
    }
    return ContractSelectionSearch(*this, rewardFloor, deadline)
        .maximizeReward(std::get<Skip>(attempt));
}
} // namespace courier
