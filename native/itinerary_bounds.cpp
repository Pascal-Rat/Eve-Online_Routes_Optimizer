#include "itinerary_bounds.hpp"
#include <cmath>

namespace courier::itinerary {
bool CapacityPrices::adjust(std::span<Amount> excess, int extraJobs, Amount capacity, Amount gap) {
    // Projected subgradient step. Floating point only suggests the next
    // prices. All comparisons against the incumbent use integer bounds.
    const double typicalLoad = std::max(1.0, double(capacity) / 5);
    if (!service && extraJobs < 0) extraJobs = 0;
    double norm = std::pow(typicalLoad * extraJobs, 2);
    for (int i = 0; i < int(excess.size()); ++i) {
        if (!cargo[i] && excess[i] < 0) excess[i] = 0;
        norm += double(excess[i]) * double(excess[i]);
    }
    if (!norm) return false;
    const double step = 1.3 * double(gap + scale) / norm;
    auto update = [step](Amount& price, double delta, Amount limit) {
        price = Amount(std::clamp(double(price) + step * delta + 0.5, 0., double(limit)));
    };
    constexpr Amount limit = Amount{1} << 48;
    update(service, typicalLoad * typicalLoad * extraJobs, limit);
    for (int i = 0; i < int(excess.size()); ++i)
        update(cargo[i], double(excess[i]), limit / std::max(Amount{1}, capacity));
    return true;
}

// All closed walks in a profile cross each boundary equally often in
// either direction. A contract must use at least one such crossing when
// its endpoints are on opposite sides, regardless of the precise visits.
std::unique_ptr<TripBound> boundTrips(const IndexedRouteProblem& problem,
                                      std::span<const WeightedPartition> cuts,
                                      const TripProfile& profile, Amount floor) {
    const int n = int(problem.tasks.size());
    int slots = n;
    if (problem.serviceSeconds) {
        Amount left = problem.horizonSeconds - Amount(profile.jumps) * problem.secondsPerJump;
        slots = int(std::min<Amount>(n, left / (2LL * problem.serviceSeconds)));
    }
    Amount capacity = problem.cargoCapacity;
    int directions = 2 * int(cuts.size());
    Amount available[2 * maxCuts] = {};
    for (int i = 0; i < directions; ++i)
        available[i] = capacity * (profile.crossings[i / 2] / 2);
    unsigned required[maxTasks] = {};
    for (int i = 0; i < n; ++i) {
        const auto& job = problem.tasks[i];
        for (int j = 0; j < int(cuts.size()); ++j) {
            int side = cuts[j].sideOf(job.pickup);
            if (side != cuts[j].sideOf(job.delivery)) required[i] |= 1u << (2 * j + side);
        }
    }
    CapacityPrices prices;
    if (slots < n) prices.service = problem.tasks[slots].reward * scale;
    Amount best = std::numeric_limits<Amount>::max();
    std::array<Amount, maxTasks> weights{};
    for (int pass = 0; pass < 96; ++pass) {
        Amount excess[2 * maxCuts] = {};
        Amount bound = prices.service * slots;
        for (int k = 0; k < directions; ++k) {
            bound += available[k] * prices.cargo[k];
            excess[k] = -available[k];
        }
        std::array<Amount, maxTasks> net{};
        int jobs = 0;
        for (int i = 0; i < n; ++i) {
            const auto& job = problem.tasks[i];
            Amount value = job.reward * scale - prices.service;
            for (unsigned bits = required[i]; bits; bits &= bits - 1)
                value -= prices.cargo[std::countr_zero(bits)] * job.volume;
            if (value <= 0) continue;
            bound += value;
            net[i] = value;
            ++jobs;
            for (unsigned bits = required[i]; bits; bits &= bits - 1)
                excess[std::countr_zero(bits)] += job.volume;
        }
        Amount gap = bound - (floor + 1) * scale;
        if (gap < 0) return nullptr;
        if (bound < best) {
            best = bound;
            weights = net;
        }
        if (!prices.adjust({excess, std::size_t(directions)}, jobs - slots, capacity, gap)) break;
    }
    auto result = std::make_unique<TripBound>();
    result->jobLimit = slots;
    result->ceiling = best;
    result->missing.build(weights);
    // Charge a single overloaded leg. A job forced aboard must either
    // use its volume there or forfeit its entire net contribution.
    Amount price = problem.tasks[n / 2].reward * scale / (2 * std::max(Amount{1}, capacity / 5));
    result->legAllowance = price * capacity;
    for (int i = 0; i < n; ++i)
        weights[i] = std::min(weights[i], price * problem.tasks[i].volume);
    result->aboard.build(weights);
    return result;
}

} // namespace courier::itinerary
