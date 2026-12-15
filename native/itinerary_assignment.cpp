#include "itinerary_assignment.hpp"
#include "itinerary_bounds.hpp"

namespace courier::itinerary {
namespace {
struct Ride {
    int pickup, delivery;
    Amount cost(const Amount* prefix) const { return prefix[delivery] - prefix[pickup]; }
};
struct Alternatives {
    int task, count;
    Ride rides[(maxLegs + 1) / 2];
    Amount penalty[(maxLegs + 1) / 2], skipPenalty;
};

// With no binding time windows, every ride can be shortened to the last
// pickup before the first delivery. Deliveries precede pickups at a visit.
int collectRides(Alternatives& options, unsigned origins, unsigned destinations) {
    int count = 0;
    while (origins && destinations) {
        destinations &= ~0u << std::countr_zero(origins);
        if (!destinations) break;
        int end = std::countr_zero(destinations);
        unsigned earlier = origins & ((1u << end) - 1);
        options.rides[count++] = {int(std::bit_width(earlier)) - 1, end};
        origins ^= earlier;
    }
    return count;
}

struct RemainingCapacity {
    Amount volume, collateral;
    int parcels;
    bool fits(const RouteTask& job) const {
        return volume >= job.volume && collateral >= job.collateral && parcels > 0;
    }
};

class AssignmentSearch {
    const IndexedRouteProblem& problem;
    BestRoute& best;
    int legs, jobLimit, count = 0;
    Alternatives options[maxTasks];
    RemainingCapacity free[maxLegs];
    Ride taken[maxTasks];
    int order[maxTasks];

    // Price the legs that would be overloaded if each job independently
    // chose its most profitable ride. Keep the tightest bound for branching.
    Amount priceRides(CapacityPrices& tightest) const {
        CapacityPrices prices;
        if (jobLimit < count) prices.service = problem.tasks[jobLimit].reward * scale / 2;
        Amount smallest = std::numeric_limits<Amount>::max();
        for (int pass = 0; pass < 48; ++pass) {
            Amount prefix[maxLegs + 1] = {}, loads[maxLegs + 1] = {};
            for (int i = 0; i < legs; ++i)
                prefix[i + 1] = prefix[i] + prices.cargo[i];
            Amount bound = prefix[legs] * problem.cargoCapacity + prices.service * jobLimit;
            int jobs = 0;
            for (int k = 0; k < count; ++k) {
                const auto& group = options[k];
                const auto& job = problem.tasks[group.task];
                Ride cheapest = group.rides[0];
                for (int i = 1; i < group.count; ++i) {
                    Ride ride = group.rides[i];
                    if (ride.cost(prefix) < cheapest.cost(prefix) ||
                        (ride.cost(prefix) == cheapest.cost(prefix) &&
                         ride.delivery - ride.pickup < cheapest.delivery - cheapest.pickup))
                        cheapest = ride;
                }
                Amount net =
                    job.reward * scale - prices.service - job.volume * cheapest.cost(prefix);
                if (net < 0) continue;
                bound += net;
                ++jobs;
                loads[cheapest.pickup] += job.volume;
                loads[cheapest.delivery] -= job.volume;
            }
            Amount gap = bound - (best.reward + 1) * scale;
            if (gap < 0) return gap;
            if (gap < smallest) {
                smallest = gap;
                tightest = prices;
            }
            Amount load = -problem.cargoCapacity;
            for (int i = 0; i < legs; ++i) {
                load += loads[i];
                loads[i] = load;
            }
            if (!prices.adjust({loads, std::size_t(legs)}, jobs - jobLimit, problem.cargoCapacity,
                               gap))
                break;
        }
        return smallest;
    }

    // Giving up a job's best net reward consumes part of the gap. A branch
    // that spends more than the gap can never beat the verified route.
    void computePenalties(const CapacityPrices& prices) {
        Amount prefix[maxLegs + 1] = {};
        for (int i = 0; i < legs; ++i)
            prefix[i + 1] = prefix[i] + prices.cargo[i];
        for (int k = 0; k < count; ++k) {
            auto& group = options[k];
            const auto& job = problem.tasks[group.task];
            group.skipPenalty = 0;
            for (int i = 0; i < group.count; ++i) {
                Amount net =
                    job.reward * scale - prices.service - job.volume * group.rides[i].cost(prefix);
                group.penalty[i] = -net;
                group.skipPenalty = std::max(group.skipPenalty, net);
            }
            for (int i = 0; i < group.count; ++i)
                group.penalty[i] += group.skipPenalty;
        }
    }

    bool fits(Ride ride, const RouteTask& job) const {
        for (int i = ride.pickup; i < ride.delivery; ++i)
            if (!free[i].fits(job)) return false;
        return true;
    }
    void reserve(Ride ride, const RouteTask& job, int sign) {
        for (int i = ride.pickup; i < ride.delivery; ++i) {
            free[i].volume -= sign * job.volume;
            free[i].collateral -= sign * job.collateral;
            free[i].parcels -= sign;
        }
    }
    void saveRoute(Amount reward) {
        VisitSequence route;
        for (int t = 0; t <= legs; ++t) {
            for (int k = 0; k < count; ++k)
                if (taken[k].delivery == t) route.push_back(-1 - options[k].task);
            for (int k = 0; k < count; ++k)
                if (taken[k].pickup == t) route.push_back(1 + options[k].task);
        }
        best.reward = reward;
        best.visits = std::move(route);
    }

    // Branch on the most constrained job first. Capacity can only shrink,
    // so jobs with no remaining ride cannot contribute to the reward.
    void branch(int remaining, int slots, Amount gap, Amount reward) {
        best.countState();
        if (remaining <= 0 || slots <= 0) {
            if (reward > best.reward) saveRoute(reward);
            return;
        }
        int next = 0, fewest = std::numeric_limits<int>::max();
        Amount largest = -1, required = 0, potential = reward;
        for (int i = 0; i < remaining; ++i) {
            const auto& group = options[order[i]];
            const auto& job = problem.tasks[group.task];
            int rides = 0;
            Amount minimum = group.skipPenalty;
            for (int j = 0; j < group.count; ++j) {
                if (group.penalty[j] > gap || !fits(group.rides[j], job)) continue;
                minimum = std::min(minimum, group.penalty[j]);
                ++rides;
            }
            if (rides) potential += job.reward;
            int ways = rides + (group.skipPenalty <= gap);
            required += minimum;
            if (required > gap) return;
            if (ways < fewest || (ways == fewest && job.volume > largest)) {
                fewest = ways;
                largest = job.volume;
                next = i;
            }
        }
        if (potential <= best.reward) return;
        std::swap(order[next], order[remaining - 1]);
        int k = order[remaining - 1];
        const auto& group = options[k];
        const auto& job = problem.tasks[group.task];
        for (int i = 0; i < group.count; ++i) {
            Ride ride = group.rides[i];
            if (group.penalty[i] > gap || !fits(ride, job)) continue;
            taken[k] = ride;
            reserve(ride, job, 1);
            branch(remaining - 1, slots - 1, gap - group.penalty[i], reward + job.reward);
            reserve(ride, job, -1);
            taken[k] = {-1, -1};
        }
        if (group.skipPenalty <= gap) branch(remaining - 1, slots, gap - group.skipPenalty, reward);
    }

  public:
    AssignmentSearch(const IndexedRouteProblem& problem, BestRoute& best, int legs, int jobLimit)
        : problem(problem), best(best), legs(legs), jobLimit(jobLimit) {}
    void solve(std::span<const unsigned> visits) {
        for (int i = 0; i < int(problem.tasks.size()); ++i) {
            auto& group = options[count];
            const auto& job = problem.tasks[i];
            group.task = i;
            group.count = collectRides(group, visits[job.pickup], visits[job.delivery]);
            if (group.count) ++count;
        }
        CapacityPrices prices;
        Amount gap = priceRides(prices);
        if (gap < 0) return;
        computePenalties(prices);
        for (int k = 0; k < count; ++k) {
            order[k] = k;
            taken[k] = {-1, -1};
        }
        for (int i = 0; i < legs; ++i)
            free[i] = {problem.cargoCapacity, problem.collateralBudget, problem.parcelLimit};
        branch(count, jobLimit, gap, 0);
    }
};
} // namespace
void assignContracts(const IndexedRouteProblem& problem, std::span<const unsigned> visits, int legs,
                     int jobLimit, BestRoute& best) {
    AssignmentSearch(problem, best, legs, jobLimit).solve(visits);
}
} // namespace courier::itinerary
