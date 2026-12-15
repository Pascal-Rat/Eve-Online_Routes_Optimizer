#include "itinerary_assignment.hpp"
#include "itinerary_bounds.hpp"
#include <limits>

namespace courier::itinerary {
namespace {
// More passes can tighten the bound, but every surviving walk pays for them.
constexpr int ridePricingPasses = 48;
constexpr int maxRides = (maxLegs + 1) / 2;
using CumulativePrices = std::array<Amount, maxLegs + 1>;

CumulativePrices cumulativePrices(const CapacityPrices& prices, int legs) {
    CumulativePrices prefix{};
    for (int leg = 0; leg < legs; ++leg) {
        prefix[leg + 1] = prefix[leg] + prices.cargo[leg];
    }
    return prefix;
}

struct Ride {
    int pickup, delivery;
    int length() const { return delivery - pickup; }
    Amount cost(const CumulativePrices& prefix) const { return prefix[delivery] - prefix[pickup]; }
};

constexpr Ride unassigned{-1, -1};

struct Alternatives {
    int task, rideCount;
    Ride rides[maxRides];
    Amount penalty[maxRides], skipPenalty;

    Ride cheapestRide(const CumulativePrices& prefix) const {
        Ride cheapest = rides[0];
        for (int index = 1; index < rideCount; ++index) {
            Ride ride = rides[index];
            if (ride.cost(prefix) < cheapest.cost(prefix) ||
                (ride.cost(prefix) == cheapest.cost(prefix) && ride.length() < cheapest.length())) {
                cheapest = ride;
            }
        }
        return cheapest;
    }
};

struct RelaxedAssignment {
    Amount ceiling;
    int extraJobs;
    std::array<Amount, maxLegs + 1> excess{};
};

struct RideBound {
    CapacityPrices prices;
    Amount penaltyBudget = std::numeric_limits<Amount>::max();
};

// With no binding time windows, every ride can be shortened to the last
// pickup before the first delivery. Deliveries precede pickups at a visit.
int collectRides(Alternatives& options, unsigned origins, unsigned destinations) {
    int count = 0;
    while (origins && destinations) {
        destinations &= ~0u << std::countr_zero(origins);
        if (!destinations) {
            break;
        }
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
    int legs, jobLimit, jobCount = 0;
    Alternatives options[maxTasks];
    RemainingCapacity remainingCapacity[maxLegs];
    Ride taken[maxTasks];
    int order[maxTasks];

    // Relax capacity by paying for every available unit, then let each job
    // choose its most profitable ride independently. Every feasible assignment
    // uses at most the capacity paid for, so its reward cannot exceed this sum.
    RelaxedAssignment relaxAssignment(const CapacityPrices& prices) const {
        auto prefix = cumulativePrices(prices, legs);
        RelaxedAssignment result{prefix[legs] * problem.cargoCapacity + prices.service * jobLimit,
                                 -jobLimit};
        for (int index = 0; index < jobCount; ++index) {
            const auto& group = options[index];
            const auto& job = problem.tasks[group.task];
            Ride ride = group.cheapestRide(prefix);
            Amount net = job.reward * scale - prices.service - job.volume * ride.cost(prefix);
            if (net < 0) {
                continue;
            }
            result.ceiling += net;
            ++result.extraJobs;
            result.excess[ride.pickup] += job.volume;
            result.excess[ride.delivery] -= job.volume;
        }
        // Convert pickup/delivery changes into overload on each leg.
        Amount load = -problem.cargoCapacity;
        for (int leg = 0; leg < legs; ++leg) {
            load += result.excess[leg];
            result.excess[leg] = load;
        }
        return result;
    }

    std::optional<RideBound> priceRides() const {
        CapacityPrices prices;
        // Start below the first excluded reward to leave room for cargo charges.
        if (jobLimit < jobCount) {
            prices.service = problem.tasks[jobLimit].reward * scale / 2;
        }
        RideBound tightest;
        const Amount target = (best.reward + 1) * scale;
        for (int pass = 0; pass < ridePricingPasses; ++pass) {
            auto [ceiling, extraJobs, excess] = relaxAssignment(prices);
            Amount gap = ceiling - target;
            // Rewards are integral. Even the relaxation cannot fund one more unit.
            if (gap < 0) {
                return std::nullopt;
            }
            if (gap < tightest.penaltyBudget) {
                tightest = {prices, gap};
            }
            if (!prices.adjust(std::span(excess).first(legs), extraJobs, problem.cargoCapacity,
                               gap)) {
                break;
            }
        }
        return tightest;
    }

    // Skipping earns zero. Each penalty measures the loss relative to the
    // best independent choice, so all losses can be charged to the same gap.
    void computePenalties(const CapacityPrices& prices) {
        auto prefix = cumulativePrices(prices, legs);
        for (int index = 0; index < jobCount; ++index) {
            auto& group = options[index];
            const auto& job = problem.tasks[group.task];
            group.skipPenalty = 0;
            for (int ride = 0; ride < group.rideCount; ++ride) {
                Amount net = job.reward * scale - prices.service -
                             job.volume * group.rides[ride].cost(prefix);
                group.penalty[ride] = -net;
                group.skipPenalty = std::max(group.skipPenalty, net);
            }
            for (int ride = 0; ride < group.rideCount; ++ride) {
                group.penalty[ride] += group.skipPenalty;
            }
        }
    }

    bool fits(Ride ride, const RouteTask& job) const {
        for (int leg = ride.pickup; leg < ride.delivery; ++leg) {
            if (!remainingCapacity[leg].fits(job)) {
                return false;
            }
        }
        return true;
    }
    enum class Space : std::uint8_t { Reserve, Release };

    void updateCapacity(Ride ride, const RouteTask& job, Space change) {
        const int sign = change == Space::Reserve ? 1 : -1;
        for (int leg = ride.pickup; leg < ride.delivery; ++leg) {
            remainingCapacity[leg].volume -= sign * job.volume;
            remainingCapacity[leg].collateral -= sign * job.collateral;
            remainingCapacity[leg].parcels -= sign;
        }
    }
    void saveRoute(Amount reward) {
        VisitSequence route;
        for (int visit = 0; visit <= legs; ++visit) {
            for (int index = 0; index < jobCount; ++index) {
                if (taken[index].delivery == visit) {
                    route.push_back(-1 - options[index].task);
                }
            }
            for (int index = 0; index < jobCount; ++index) {
                if (taken[index].pickup == visit) {
                    route.push_back(1 + options[index].task);
                }
            }
        }
        best.reward = reward;
        best.visits = std::move(route);
    }

    // Examine only undecided jobs. Pick the fewest choices, breaking ties by
    // volume so large parcels can rule out conflicting rides early.
    std::optional<int> nextJobPosition(int remaining, Amount penaltyBudget, Amount reward) const {
        int position = 0;
        int fewestChoices = std::numeric_limits<int>::max();
        Amount largestVolume = -1;
        Amount requiredPenalty = 0;
        Amount optimisticReward = reward;
        for (int candidate = 0; candidate < remaining; ++candidate) {
            const auto& group = options[order[candidate]];
            const auto& job = problem.tasks[group.task];
            int feasibleRides = 0;
            Amount minimumPenalty = group.skipPenalty;
            for (int ride = 0; ride < group.rideCount; ++ride) {
                if (group.penalty[ride] > penaltyBudget || !fits(group.rides[ride], job)) {
                    continue;
                }
                minimumPenalty = std::min(minimumPenalty, group.penalty[ride]);
                ++feasibleRides;
            }
            // Every job must either ride or be skipped. Capacity only shrinks,
            // so summing the cheapest remaining choices understates the loss.
            requiredPenalty += minimumPenalty;
            if (requiredPenalty > penaltyBudget) {
                return std::nullopt;
            }
            if (feasibleRides) {
                optimisticReward += job.reward;
            }
            int choices = feasibleRides + (group.skipPenalty <= penaltyBudget);
            if (choices < fewestChoices ||
                (choices == fewestChoices && job.volume > largestVolume)) {
                fewestChoices = choices;
                largestVolume = job.volume;
                position = candidate;
            }
        }
        // Even counting every job that fits alone cannot improve the route.
        if (optimisticReward <= best.reward) {
            return std::nullopt;
        }
        return position;
    }

    void branch(int remaining, int slots, Amount penaltyBudget, Amount reward) {
        best.countState();
        if (remaining <= 0 || slots <= 0) {
            if (reward > best.reward) {
                saveRoute(reward);
            }
            return;
        }
        auto next = nextJobPosition(remaining, penaltyBudget, reward);
        if (!next) {
            return;
        }
        // Move the chosen job outside the undecided prefix. Children can
        // permute the prefix freely, so the order needs no undo operation.
        --remaining;
        std::swap(order[*next], order[remaining]);
        int index = order[remaining];
        const auto& group = options[index];
        const auto& job = problem.tasks[group.task];
        for (int choice = 0; choice < group.rideCount; ++choice) {
            Ride ride = group.rides[choice];
            Amount penalty = group.penalty[choice];
            if (penalty > penaltyBudget || !fits(ride, job)) {
                continue;
            }
            taken[index] = ride;
            updateCapacity(ride, job, Space::Reserve);
            branch(remaining, slots - 1, penaltyBudget - penalty, reward + job.reward);
            updateCapacity(ride, job, Space::Release);
            taken[index] = unassigned;
        }
        if (group.skipPenalty <= penaltyBudget) {
            branch(remaining, slots, penaltyBudget - group.skipPenalty, reward);
        }
    }

  public:
    AssignmentSearch(const IndexedRouteProblem& problem, BestRoute& best, int legs, int jobLimit)
        : problem(problem), best(best), legs(legs), jobLimit(jobLimit) {}
    void solve(std::span<const unsigned> visits) {
        for (int taskIndex = 0; taskIndex < int(problem.tasks.size()); ++taskIndex) {
            auto& group = options[jobCount];
            const auto& job = problem.tasks[taskIndex];
            group.task = taskIndex;
            group.rideCount = collectRides(group, visits[job.pickup], visits[job.delivery]);
            if (group.rideCount) {
                ++jobCount;
            }
        }
        auto bound = priceRides();
        if (!bound) {
            return;
        }
        computePenalties(bound->prices);
        for (int index = 0; index < jobCount; ++index) {
            order[index] = index;
            taken[index] = unassigned;
        }
        for (int leg = 0; leg < legs; ++leg) {
            remainingCapacity[leg] = {problem.cargoCapacity, problem.collateralBudget,
                                      problem.parcelLimit};
        }
        branch(jobCount, jobLimit, bound->penaltyBudget, 0);
    }
};
} // namespace
void assignContracts(const IndexedRouteProblem& problem, std::span<const unsigned> visits, int legs,
                     int jobLimit, BestRoute& best) {
    AssignmentSearch(problem, best, legs, jobLimit).solve(visits);
}
} // namespace courier::itinerary
