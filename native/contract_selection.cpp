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
// Poll periodically even when repeated alternatives skip the feasibility test.
constexpr int deadlineCheckInterval = 512;

// Cumulative rewards start at zero. For a suffix beginning at k,
// prefix[k + n] - prefix[k] is the reward from its first n jobs.
int jobsToExceed(std::span<const Amount> prefix, Amount target) {
    auto firstHigher = std::upper_bound(prefix.begin(), prefix.end(), prefix.front() + target);
    return int(firstHigher - prefix.begin());
}

// The candidate is already included in the proposed reward. Earlier viable
// jobs pay at least as much as any later job, so taking those first gives
// the smallest possible number of extra pickups and deliveries.
int minimumOtherJobs(Amount shortfall, std::span<const Amount> viablePrefix,
                     std::span<const Amount> laterPrefix) {
    if (shortfall < 0) {
        return 0;
    }
    if (viablePrefix.back() > shortfall) {
        return jobsToExceed(viablePrefix, shortfall);
    }
    int viableCount = int(viablePrefix.size()) - 1;
    return viableCount + jobsToExceed(laterPrefix, shortfall - viablePrefix.back());
}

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
        if (++feasibilityChecks % deadlineCheckInterval == 0) {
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
    bool hasDominatingAlternative(std::span<const int> skipped, const RouteTask& job) const {
        return std::any_of(skipped.rbegin(), skipped.rend(), [&](int index) {
            const auto& earlier = problem.tasks[index];
            return earlier.pickup == job.pickup && earlier.delivery == job.delivery &&
                   earlier.volume <= job.volume && earlier.collateral <= job.collateral &&
                   earlier.latestPickup >= job.latestPickup &&
                   earlier.deliveryLimit >= job.deliveryLimit;
        });
    }

    SelectionBranch buildSelectionBranch(int selectedCount, std::span<const int> candidates,
                                         Amount reward, Amount remainingCollateral) {
        SelectionBranch result{{}, reward, remainingCollateral, reward};
        // Jobs are sorted by decreasing reward. Their cumulative sums
        // are nondecreasing. Keep a second prefix without rejected jobs.
        std::vector<Amount> allPrefix{0}, viablePrefix{0};
        allPrefix.reserve(candidates.size() + 1);
        viablePrefix.reserve(candidates.size() + 1);
        for (int index : candidates) {
            allPrefix.push_back(allPrefix.back() + problem.tasks[index].reward);
        }
        for (int position = 0; position < int(candidates.size()); ++position) {
            // The kept prefix plus the entire unchecked suffix overestimates
            // every completion, even if the remaining jobs are mutually exclusive.
            Amount uncheckedReward = allPrefix.back() - allPrefix[position];
            if (reward + viablePrefix.back() + uncheckedReward <= bestReward) {
                break;
            }
            int taskIndex = candidates[position];
            const auto& job = problem.tasks[taskIndex];
            if (!problem.rollingCollateral && job.collateral > remainingCollateral) {
                continue;
            }
            Amount proposedReward = reward + job.reward;
            auto laterPrefix = std::span(allPrefix).subspan(position + 1);
            int otherJobs =
                minimumOtherJobs(bestReward - proposedReward, viablePrefix, laterPrefix);
            selectedTasks[selectedCount] = taskIndex;
            if (!canFitSelection(selectedCount + 1, selectedCount + 1 + otherJobs)) {
                // A failed full manifest rules out every superset. A partial
                // test reserved time for future jobs, so its failure cannot.
                if (otherJobs == 0 && infeasibleSelections.size() < maxInfeasibleSelections) {
                    infeasibleSelections.emplace_back(selectedTasks.begin() +
                                                          problem.mandatoryCount,
                                                      selectedTasks.begin() + selectedCount + 1);
                }
                continue;
            }
            if (proposedReward > bestReward) {
                bestReward = proposedReward;
                route = stopOrder.route;
            }
            result.candidates.push_back(taskIndex);
            viablePrefix.push_back(viablePrefix.back() + job.reward);
        }
        result.potentialReward = reward + viablePrefix.back();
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
            if (current.nextCandidate % deadlineCheckInterval == 0) {
                checkDeadline();
            }
            if (hasDominatingAlternative(std::span(current.candidates).first(position), job)) {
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
