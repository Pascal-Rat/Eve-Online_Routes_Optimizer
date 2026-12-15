#include "search_policy.hpp"

namespace courier {
namespace {
// All parcels travel the same lane. With no binding deadlines, any feasible
// route can unload each batch together. Only the contents of each trip matter.
struct TripLoad {
    Amount load = 0;
    int count = 0;
    bool operator==(const TripLoad&) const = default;
};

class SingleLaneSearch {
    const IndexedRouteProblem& problem;
    const Clock::time_point deadline;
    const Amount firstTripSeconds, roundTripSeconds;
    std::vector<TripLoad> trips;
    std::vector<int> assignment;
    std::vector<Amount> rewardPrefix{0}, lightestRemaining;
    std::optional<VisitSequence> route;
    Amount bestReward;
    std::uint64_t states = 0;

    // Optimistically fill each trip with the lightest remaining parcel, then
    // award the highest remaining rewards for all those slots.
    int remainingSlotBound(int nextTask, Amount elapsed) const {
        auto space = [&](TripLoad trip) {
            Amount count = std::min(problem.parcelLimit - trip.count, int(problem.tasks.size()));
            if (lightestRemaining[nextTask]) {
                count = std::min(count,
                                 (problem.cargoCapacity - trip.load) / lightestRemaining[nextTask]);
            }
            return int(count);
        };
        int slots = 0;
        for (auto trip : trips) {
            slots += space(trip);
        }
        Amount travel = trips.empty() ? firstTripSeconds : roundTripSeconds;
        Amount spare = problem.horizonSeconds - elapsed;
        if (travel <= spare) {
            Amount extra = 1 + (spare - travel) / roundTripSeconds;
            slots += int(std::min(extra, Amount(problem.tasks.size()))) * space({});
        }
        if (problem.serviceSeconds) {
            slots = int(std::min<Amount>(slots, spare / (2LL * problem.serviceSeconds)));
        }
        return std::min(slots, int(problem.tasks.size()) - nextTask);
    }

    void saveBestPacking(int nextTask, Amount reward) {
        bestReward = reward;
        route.emplace();
        for (int tripIndex = 0; tripIndex < int(trips.size()); ++tripIndex) {
            for (int sign : {1, -1}) {
                for (int taskIndex = 0; taskIndex < nextTask; ++taskIndex) {
                    if (assignment[taskIndex] == tripIndex) {
                        route->push_back(sign * (taskIndex + 1));
                    }
                }
            }
        }
    }

    bool assignNextParcel(int taskIndex, Amount elapsed, Amount funds, Amount reward) {
        if (++states % 1024 == 0 && Clock::now() >= deadline) {
            return false;
        }
        if (reward > bestReward) {
            saveBestPacking(taskIndex, reward);
        }
        if (taskIndex == int(problem.tasks.size())) {
            return true;
        }
        int slots = remainingSlotBound(taskIndex, elapsed);
        if (reward + (rewardPrefix[taskIndex + slots] - rewardPrefix[taskIndex]) <= bestReward) {
            return true;
        }

        const auto& job = problem.tasks[taskIndex];
        if (job.collateral <= funds) {
            int tripCount = int(trips.size());
            for (int tripIndex = 0; tripIndex <= tripCount; ++tripIndex) {
                Amount finishSeconds = elapsed + 2LL * problem.serviceSeconds;
                TripLoad previousLoad;
                if (tripIndex == tripCount) {
                    finishSeconds += tripCount ? roundTripSeconds : firstTripSeconds;
                } else {
                    previousLoad = trips[tripIndex];
                    // Equal loads and counts make two trips interchangeable.
                    if (std::find(trips.begin(), trips.begin() + tripIndex, previousLoad) !=
                        trips.begin() + tripIndex) {
                        continue;
                    }
                }
                if (finishSeconds > problem.horizonSeconds ||
                    previousLoad.count >= problem.parcelLimit ||
                    job.volume > problem.cargoCapacity - previousLoad.load) {
                    continue;
                }
                if (tripIndex == tripCount) {
                    trips.emplace_back();
                }
                trips[tripIndex] = {previousLoad.load + job.volume, previousLoad.count + 1};
                assignment[taskIndex] = tripIndex;
                if (!assignNextParcel(taskIndex + 1, finishSeconds, funds - job.collateral,
                                      reward + job.reward)) {
                    return false;
                }
                if (tripIndex == tripCount) {
                    trips.pop_back();
                } else {
                    trips[tripIndex] = previousLoad;
                }
            }
        }
        assignment[taskIndex] = -1;
        return assignNextParcel(taskIndex + 1, elapsed, funds, reward);
    }

  public:
    SingleLaneSearch(const IndexedRouteProblem& problem, Amount rewardFloor, double seconds,
                     int from, int to)
        : problem(problem), deadline(searchDeadline(seconds)),
          firstTripSeconds(Amount(problem.distance[0][from] + problem.distance[from][to] +
                                  problem.jumpsToFinish(to)) *
                           problem.secondsPerJump),
          roundTripSeconds(2LL * problem.distance[from][to] * problem.secondsPerJump),
          assignment(problem.tasks.size()), lightestRemaining(problem.tasks.size()),
          bestReward(rewardFloor) {
        for (const auto& job : problem.tasks) {
            rewardPrefix.push_back(rewardPrefix.back() + job.reward);
        }
        Amount volume = problem.cargoCapacity;
        for (int i = int(problem.tasks.size()) - 1; i >= 0; --i) {
            volume = std::min(volume, problem.tasks[i].volume);
            lightestRemaining[i] = volume;
        }
    }

    RewardSearchResult maximizeReward() {
        bool complete = Clock::now() < deadline &&
                        assignNextParcel(0, 0, problem.collateralBudget, 0) &&
                        Clock::now() < deadline;
        return {complete, bestReward, route, states};
    }
};
} // namespace

std::optional<RewardSearchResult> IndexedRouteProblem::solveSingleLane(Amount rewardFloor,
                                                                       double seconds) const {
    auto lane = singleLane(*this);
    if (!lane) {
        return std::nullopt;
    }
    return SingleLaneSearch(*this, rewardFloor, seconds, lane->pickup, lane->delivery)
        .maximizeReward();
}
} // namespace courier
