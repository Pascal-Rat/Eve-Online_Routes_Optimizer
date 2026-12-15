#include "problem.hpp"

namespace courier {
namespace {
// All parcels travel the same lane. With no binding deadlines, any feasible
// route can unload each batch together. Only the contents of each trip matter.
struct Trip {
    Amount load = 0;
    int count = 0;
    bool operator==(const Trip&) const = default;
};

class BatchSearch {
    const Problem& p;
    const Clock::time_point end;
    const Amount firstTrip, roundTrip;
    std::vector<Trip> trips;
    std::vector<int> assignment;
    std::vector<Amount> prefix{0}, lightest;
    std::optional<Route> route;
    Amount best;
    std::uint64_t states = 0;

    // Optimistically fill each trip with the lightest remaining parcel, then
    // award the highest remaining rewards for all those slots.
    int freeSlots(int next, Amount elapsed) const {
        auto space = [&](Trip trip) {
            Amount count = std::min(p.parcels - trip.count, int(p.jobs.size()));
            if (lightest[next]) count = std::min(count, (p.capacity - trip.load) / lightest[next]);
            return int(count);
        };
        int free = 0;
        for (auto trip : trips)
            free += space(trip);
        Amount travel = trips.empty() ? firstTrip : roundTrip;
        Amount spare = p.horizon - elapsed;
        if (travel <= spare) {
            Amount extra = 1 + (spare - travel) / roundTrip;
            free += int(std::min(extra, Amount(p.jobs.size()))) * space({});
        }
        if (p.service) free = int(std::min<Amount>(free, spare / (2LL * p.service)));
        return std::min(free, int(p.jobs.size()) - next);
    }

    void save(int next, Amount reward) {
        best = reward;
        route.emplace();
        for (int t = 0; t < int(trips.size()); ++t) {
            for (int sign : {1, -1})
                for (int i = 0; i < next; ++i)
                    if (assignment[i] == t) route->push_back(sign * (i + 1));
        }
    }

    bool visit(int i, Amount elapsed, Amount funds, Amount reward) {
        if (++states % 1024 == 0 && Clock::now() >= end) return false;
        if (reward > best) save(i, reward);
        if (i == int(p.jobs.size())) return true;
        int slots = freeSlots(i, elapsed);
        if (reward + (prefix[i + slots] - prefix[i]) <= best) return true;

        const auto& job = p.jobs[i];
        if (job.collateral <= funds) {
            int used = int(trips.size());
            for (int t = 0; t <= used; ++t) {
                Amount time = elapsed + 2LL * p.service;
                Trip old;
                if (t == used) {
                    time += used ? roundTrip : firstTrip;
                } else {
                    old = trips[t];
                    // Equal loads and counts make two trips interchangeable.
                    if (std::find(trips.begin(), trips.begin() + t, old) != trips.begin() + t)
                        continue;
                }
                if (time > p.horizon || old.count >= p.parcels ||
                    job.volume > p.capacity - old.load)
                    continue;
                if (t == used) trips.emplace_back();
                trips[t] = {old.load + job.volume, old.count + 1};
                assignment[i] = t;
                if (!visit(i + 1, time, funds - job.collateral, reward + job.reward)) return false;
                if (t == used)
                    trips.pop_back();
                else
                    trips[t] = old;
            }
        }
        assignment[i] = -1;
        return visit(i + 1, elapsed, funds, reward);
    }

  public:
    BatchSearch(const Problem& problem, Amount floor, double seconds, int from, int to)
        : p(problem), end(deadline(seconds)),
          firstTrip(Amount(p.distance[0][from] + p.distance[from][to] + p.home(to)) * p.jump),
          roundTrip(2LL * p.distance[from][to] * p.jump), assignment(p.jobs.size()),
          lightest(p.jobs.size()), best(floor) {
        for (const auto& job : p.jobs)
            prefix.push_back(prefix.back() + job.reward);
        Amount volume = p.capacity;
        for (int i = int(p.jobs.size()) - 1; i >= 0; --i) {
            volume = std::min(volume, p.jobs[i].volume);
            lightest[i] = volume;
        }
    }

    Result run() {
        bool complete = Clock::now() < end && visit(0, 0, p.budget, 0) && Clock::now() < end;
        return {complete, best, route, states};
    }
};
} // namespace

std::optional<Result> Problem::batches(Amount floor, double seconds) const {
    if (rolling || mandatory || !symmetric || jobs.empty() || jobs.size() > 1024 ||
        Amount(home(0)) * jump > horizon)
        return std::nullopt;
    int from = jobs.front().pickup, to = jobs.front().delivery;
    if (distance[from][to] == 0) return std::nullopt;
    for (const auto& job : jobs) {
        if (job.pickup != from || job.delivery != to || job.due < horizon ||
            job.lastPickup < horizon)
            return std::nullopt;
    }
    return BatchSearch(*this, floor, seconds, from, to).run();
}
} // namespace courier
