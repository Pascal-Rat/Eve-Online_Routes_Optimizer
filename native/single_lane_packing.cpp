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

// Each parent records which parcel it just loaded and the next trip to try.
// Skipping a parcel advances the current frame without growing the stack.
struct PackingFrame {
    int task;
    Amount elapsed, funds, reward;
    int nextTrip = 0;
    int skipped = -1;
};

class SingleLaneSearch {
    const IndexedRouteProblem& problem;
    const Clock::time_point deadline;
    const Amount firstTripSeconds, roundTripSeconds;
    std::vector<TripLoad> trips;
    std::vector<PackingFrame> stack;
    std::vector<Amount> rewardPrefix{0}, lightestRemaining;
    std::optional<std::vector<std::vector<int>>> bestLoads;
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
        Amount slots = 0;
        for (auto trip : trips) {
            slots += space(trip);
        }
        Amount travel = trips.empty() ? firstTripSeconds : roundTripSeconds;
        Amount spare = problem.horizonSeconds - elapsed;
        if (travel <= spare) {
            Amount extra = 1 + (spare - travel) / roundTripSeconds;
            slots += std::min(extra, Amount(problem.tasks.size())) * space({});
        }
        if (problem.serviceSeconds) {
            slots = std::min<Amount>(slots, spare / (2LL * problem.serviceSeconds));
        }
        return int(std::min<Amount>(slots, int(problem.tasks.size()) - nextTask));
    }

    void rememberPacking() {
        bestReward = stack.back().reward;
        bestLoads.emplace(trips.size());
        for (std::size_t i = 0; i + 1 < stack.size(); ++i) {
            const auto& choice = stack[i];
            (*bestLoads)[choice.nextTrip - 1].push_back(choice.task + 1);
        }
    }

    // Already tried a higher-paying parcel on this lane? If it used no
    // more space or collateral, it could replace this one in any completion.
    bool dominated(const PackingFrame& frame) const {
        if (frame.skipped < 0) {
            return false;
        }
        const auto& earlier = problem.tasks[frame.skipped];
        const auto& job = problem.tasks[frame.task];
        return earlier.volume <= job.volume && earlier.collateral <= job.collateral;
    }

    bool tryLoad(PackingFrame& frame) {
        const auto& job = problem.tasks[frame.task];
        if (job.collateral > frame.funds) {
            return false;
        }
        while (frame.nextTrip <= int(trips.size())) {
            int index = frame.nextTrip++;
            bool newTrip = index == int(trips.size());
            Amount elapsed = frame.elapsed + 2LL * problem.serviceSeconds;
            if (newTrip) {
                elapsed += trips.empty() ? firstTripSeconds : roundTripSeconds;
            }
            TripLoad load = newTrip ? TripLoad{} : trips[index];
            if (elapsed > problem.horizonSeconds || load.count >= problem.parcelLimit ||
                job.volume > problem.cargoCapacity - load.load) {
                continue;
            }
            // Equal loads and counts make two trips interchangeable.
            if (!newTrip &&
                std::find(trips.begin(), trips.begin() + index, load) != trips.begin() + index) {
                continue;
            }
            if (newTrip) {
                trips.emplace_back();
            }
            trips[index] = {load.load + job.volume, load.count + 1};
            stack.push_back({frame.task + 1, elapsed, frame.funds - job.collateral,
                             frame.reward + job.reward, 0, frame.skipped});
            return true;
        }
        return false;
    }

    void backtrack() {
        stack.pop_back();
        if (stack.empty()) {
            return;
        }
        const auto& parent = stack.back();
        auto& trip = trips[parent.nextTrip - 1];
        trip.load -= problem.tasks[parent.task].volume;
        if (--trip.count == 0) {
            trips.pop_back(); // Only the last trip can become empty.
        }
    }

    bool canImprove(const PackingFrame& frame) const {
        if (frame.task == int(problem.tasks.size())) {
            return false;
        }
        int slots = remainingSlotBound(frame.task, frame.elapsed);
        return frame.reward + (rewardPrefix[frame.task + slots] - rewardPrefix[frame.task]) >
               bestReward;
    }

    std::optional<VisitSequence> bestRoute() const {
        if (!bestLoads) {
            return std::nullopt;
        }
        VisitSequence route;
        for (const auto& load : *bestLoads) {
            route.insert(route.end(), load.begin(), load.end());
            for (int code : load) {
                route.push_back(-code);
            }
        }
        return route;
    }

  public:
    SingleLaneSearch(const IndexedRouteProblem& problem, Amount rewardFloor, double seconds,
                     int from, int to)
        : problem(problem), deadline(searchDeadline(seconds)),
          firstTripSeconds(Amount(problem.distance[0][from] + problem.distance[from][to] +
                                  problem.jumpsToFinish(to)) *
                           problem.secondsPerJump),
          roundTripSeconds(2LL * problem.distance[from][to] * problem.secondsPerJump),
          lightestRemaining(problem.tasks.size()), bestReward(rewardFloor) {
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
        stack.push_back({0, 0, problem.collateralBudget, 0});
        while (!stack.empty()) {
            auto& current = stack.back();
            if (++states % 1024 == 1 && Clock::now() >= deadline) {
                if (current.reward > bestReward) {
                    rememberPacking();
                }
                return {false, bestReward, bestRoute(), states};
            }
            // Rewards are nonnegative. Only copy a load when leaving its branch.
            if (!canImprove(current)) {
                if (current.reward > bestReward) {
                    rememberPacking();
                }
                backtrack();
                continue;
            }
            if (!dominated(current)) {
                if (tryLoad(current)) {
                    continue;
                }
                current.skipped = current.task;
            }
            ++current.task;
            current.nextTrip = 0;
        }
        return {true, bestReward, bestRoute(), states};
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
