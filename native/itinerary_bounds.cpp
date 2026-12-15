#include "itinerary_bounds.hpp"
#include <cmath>
#include <limits>

namespace courier::itinerary {
namespace {
// A profile is reused by many walks, so we spend more passes pricing it
// than pricing an individual walk. Stopping early only loosens the bound.
constexpr int profilePricingPasses = 96;
constexpr int typicalParcelsPerHold = 5;
constexpr double priceStepMultiplier = 1.3;
constexpr Amount priceLimit = Amount{1} << 48; // Fixed-point arithmetic headroom.

// Start with half the median reward for a typical parcel on one crowded leg.
Amount initialLegPrice(const IndexedRouteProblem& problem) {
    Amount medianReward = problem.tasks[problem.tasks.size() / 2].reward;
    Amount typicalVolume = std::max(Amount{1}, problem.cargoCapacity / typicalParcelsPerHold);
    return medianReward * scale / (2 * typicalVolume);
}

int availableJobSlots(const IndexedRouteProblem& problem, int jumps) {
    int jobs = int(problem.tasks.size());
    if (!problem.serviceSeconds) {
        return jobs;
    }
    Amount seconds = problem.horizonSeconds - Amount(jumps) * problem.secondsPerJump;
    return int(std::min<Amount>(jobs, seconds / (2LL * problem.serviceSeconds)));
}

// Each partition contributes two bits, one for each direction of travel.
unsigned requiredCrossings(const RouteTask& job, std::span<const WeightedPartition> cuts) {
    unsigned required = 0;
    for (int cut = 0; cut < int(cuts.size()); ++cut) {
        int side = cuts[cut].sideOf(job.pickup);
        if (side != cuts[cut].sideOf(job.delivery)) {
            required |= 1u << (2 * cut + side);
        }
    }
    return required;
}

} // namespace

bool CapacityPrices::adjust(std::span<Amount> excess, int extraJobs, Amount capacity, Amount gap) {
    // Projected subgradient step. Floating point only suggests the next
    // prices. All comparisons against the incumbent use integer bounds.
    const double typicalLoad = std::max(1.0, double(capacity) / typicalParcelsPerHold);
    // A zero price cannot decrease. Exclude such directions from the step size.
    if (!service && extraJobs < 0) {
        extraJobs = 0;
    }
    double squaredNorm = std::pow(typicalLoad * extraJobs, 2);
    for (int i = 0; i < int(excess.size()); ++i) {
        if (!cargo[i] && excess[i] < 0) {
            excess[i] = 0;
        }
        squaredNorm += double(excess[i]) * double(excess[i]);
    }
    if (!squaredNorm) {
        return false;
    }
    const double step = priceStepMultiplier * double(gap + scale) / squaredNorm;
    auto update = [step](Amount& price, double delta, Amount limit) {
        price = Amount(std::clamp(double(price) + step * delta + 0.5, 0., double(limit)));
    };
    update(service, typicalLoad * typicalLoad * extraJobs, priceLimit);
    for (int i = 0; i < int(excess.size()); ++i) {
        update(cargo[i], double(excess[i]), priceLimit / std::max(Amount{1}, capacity));
    }
    return true;
}

// All closed walks in a profile cross each boundary equally often in
// either direction. A contract must use at least one such crossing when
// its endpoints are on opposite sides, regardless of the precise visits.
std::unique_ptr<TripBound> boundTrips(const IndexedRouteProblem& problem,
                                      std::span<const WeightedPartition> cuts,
                                      const TripProfile& profile, Amount floor) {
    const int taskCount = int(problem.tasks.size());
    const int slots = availableJobSlots(problem, profile.jumps);
    const Amount capacity = problem.cargoCapacity;
    const int directions = 2 * int(cuts.size());
    Amount available[2 * maxCuts] = {};
    for (int direction = 0; direction < directions; ++direction) {
        available[direction] = capacity * (profile.crossings[direction / 2] / 2);
    }
    unsigned required[maxTasks] = {};
    for (int task = 0; task < taskCount; ++task) {
        required[task] = requiredCrossings(problem.tasks[task], cuts);
    }

    CapacityPrices prices;
    if (slots < taskCount) {
        prices.service = problem.tasks[slots].reward * scale;
    }
    Amount tightestCeiling = std::numeric_limits<Amount>::max();
    std::array<Amount, maxTasks> weights{};
    for (int pass = 0; pass < profilePricingPasses; ++pass) {
        Amount excess[2 * maxCuts] = {};
        Amount bound = prices.service * slots;
        for (int direction = 0; direction < directions; ++direction) {
            bound += available[direction] * prices.cargo[direction];
            excess[direction] = -available[direction];
        }
        std::array<Amount, maxTasks> netRewards{};
        int jobs = 0;
        for (int task = 0; task < taskCount; ++task) {
            const auto& job = problem.tasks[task];
            Amount value = job.reward * scale - prices.service;
            for (unsigned bits = required[task]; bits; bits &= bits - 1) {
                value -= prices.cargo[std::countr_zero(bits)] * job.volume;
            }
            if (value <= 0) {
                continue;
            }
            bound += value;
            netRewards[task] = value;
            ++jobs;
            for (unsigned bits = required[task]; bits; bits &= bits - 1) {
                excess[std::countr_zero(bits)] += job.volume;
            }
        }
        // Relaxed jobs pay only for unavoidable crossings. Even this optimistic
        // reward must reach the next integer above the verified floor.
        Amount gap = bound - (floor + 1) * scale;
        if (gap < 0) {
            return nullptr;
        }
        if (bound < tightestCeiling) {
            tightestCeiling = bound;
            weights = netRewards;
        }
        if (!prices.adjust({excess, std::size_t(directions)}, jobs - slots, capacity, gap)) {
            break;
        }
    }
    auto result = std::make_unique<TripBound>();
    result->jobLimit = slots;
    result->ceiling = tightestCeiling;
    result->missing.build(weights);
    // Charge a single overloaded leg. A job forced aboard must either
    // use its volume there or forfeit its entire net contribution.
    Amount price = initialLegPrice(problem);
    result->legAllowance = price * capacity;
    for (int task = 0; task < taskCount; ++task) {
        weights[task] = std::min(weights[task], price * problem.tasks[task].volume);
    }
    result->aboard.build(weights);
    return result;
}

} // namespace courier::itinerary
