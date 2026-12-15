#include "indexed_route_problem.hpp"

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
            if (lightestRemaining[nextTask])
                count = std::min(count,
                                 (problem.cargoCapacity - trip.load) / lightestRemaining[nextTask]);
            return int(count);
        };
        int free = 0;
        for (auto trip : trips)
            free += space(trip);
        Amount travel = trips.empty() ? firstTripSeconds : roundTripSeconds;
        Amount spare = problem.horizonSeconds - elapsed;
        if (travel <= spare) {
            Amount extra = 1 + (spare - travel) / roundTripSeconds;
            free += int(std::min(extra, Amount(problem.tasks.size()))) * space({});
        }
        if (problem.serviceSeconds)
            free = int(std::min<Amount>(free, spare / (2LL * problem.serviceSeconds)));
        return std::min(free, int(problem.tasks.size()) - nextTask);
    }

    void saveBestPacking(int nextTask, Amount reward) {
        bestReward = reward;
        route.emplace();
        for (int t = 0; t < int(trips.size()); ++t) {
            for (int sign : {1, -1})
                for (int i = 0; i < nextTask; ++i)
                    if (assignment[i] == t) route->push_back(sign * (i + 1));
        }
    }

    bool assignNextParcel(int i, Amount elapsed, Amount funds, Amount reward) {
        if (++states % 1024 == 0 && Clock::now() >= deadline) return false;
        if (reward > bestReward) saveBestPacking(i, reward);
        if (i == int(problem.tasks.size())) return true;
        int slots = remainingSlotBound(i, elapsed);
        if (reward + (rewardPrefix[i + slots] - rewardPrefix[i]) <= bestReward) return true;

        const auto& job = problem.tasks[i];
        if (job.collateral <= funds) {
            int used = int(trips.size());
            for (int t = 0; t <= used; ++t) {
                Amount time = elapsed + 2LL * problem.serviceSeconds;
                TripLoad old;
                if (t == used) {
                    time += used ? roundTripSeconds : firstTripSeconds;
                } else {
                    old = trips[t];
                    // Equal loads and counts make two trips interchangeable.
                    if (std::find(trips.begin(), trips.begin() + t, old) != trips.begin() + t)
                        continue;
                }
                if (time > problem.horizonSeconds || old.count >= problem.parcelLimit ||
                    job.volume > problem.cargoCapacity - old.load)
                    continue;
                if (t == used) trips.emplace_back();
                trips[t] = {old.load + job.volume, old.count + 1};
                assignment[i] = t;
                if (!assignNextParcel(i + 1, time, funds - job.collateral, reward + job.reward))
                    return false;
                if (t == used)
                    trips.pop_back();
                else
                    trips[t] = old;
            }
        }
        assignment[i] = -1;
        return assignNextParcel(i + 1, elapsed, funds, reward);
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
        for (const auto& job : problem.tasks)
            rewardPrefix.push_back(rewardPrefix.back() + job.reward);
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
    if (rollingCollateral || mandatoryCount || !symmetric || tasks.empty() || tasks.size() > 1024 ||
        Amount(jumpsToFinish(0)) * secondsPerJump > horizonSeconds)
        return std::nullopt;
    int from = tasks.front().pickup, to = tasks.front().delivery;
    if (distance[from][to] == 0) return std::nullopt;
    for (const auto& job : tasks) {
        if (job.pickup != from || job.delivery != to || job.deliveryLimit < horizonSeconds ||
            job.latestPickup < horizonSeconds)
            return std::nullopt;
    }
    return SingleLaneSearch(*this, rewardFloor, seconds, from, to).maximizeReward();
}
} // namespace courier
