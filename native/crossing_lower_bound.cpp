#include "crossing_lower_bound.hpp"

namespace courier {
std::vector<WeightedPartition> partitionJumpDistances(const IndexedRouteProblem& problem) {
    // Enumerate each partition once, keeping the start on side zero.
    // The limit bounds preprocessing work, never the number of eligible tasks.
    const int n = int(problem.distance.size());
    if (!problem.symmetric || n > WeightedPartition::maxSystems) return {};
    JumpMatrix residual = problem.distance;
    for (auto& row : residual)
        for (auto& value : row)
            value *= 2;
    std::vector<WeightedPartition> result;
    for (;;) {
        int bestScore = 0;
        WeightedPartition best{};
        for (unsigned mask = 2; mask < (1u << n); mask += 2) {
            WeightedPartition cut{mask, 2000000};
            // Preserve the triangle inequality after subtracting the charge.
            // A detour across this cut and back pays twice.
            for (int a = 0; a < n && cut.weight; ++a)
                for (int b = 0; b < n && cut.weight; ++b) {
                    if (cut.sideOf(a) == cut.sideOf(b)) continue;
                    for (int c = a; c < n; ++c) {
                        if (cut.sideOf(a) != cut.sideOf(c)) continue;
                        const int slack = residual[a][b] + residual[b][c] - residual[a][c];
                        cut.weight = std::min(cut.weight, slack / 2);
                    }
                }
            const int size = std::popcount(mask);
            const int score = cut.weight * size * (n - size);
            if (score > bestScore) {
                best = cut;
                bestScore = score;
            }
        }
        if (!bestScore) return result;
        result.push_back(best);
        for (int i = 0; i < n; ++i)
            for (int j = 0; j < n; ++j)
                if (best.sideOf(i) != best.sideOf(j)) residual[i][j] -= best.weight;
    }
}

void TripCounts::precompute(const IndexedRouteProblem& problem, WeightedPartition split,
                            int originSide, Clock::time_point deadline) {
    taskBits.resize(problem.tasks.size());
    std::vector<int> tasks;
    for (int i = 0; i < int(problem.tasks.size()); ++i) {
        const auto& job = problem.tasks[i];
        int from = job.kind == TaskKind::Aboard ? 0 : job.pickup;
        if (split.sideOf(from) == originSide && split.sideOf(job.delivery) != originSide)
            tasks.push_back(i);
    }
    if (tasks.size() > maxItems) {
        trips.clear();
        // At most 65,535 tasks contribute to either count. Even a load
        // of zero-volume parcels requires a trip across the boundary.
        for (int i : tasks) {
            bool separate =
                problem.parcelLimit == 1 || problem.tasks[i].volume > problem.cargoCapacity / 2;
            taskBits[i] = 1 + (separate ? dedicated : 0);
        }
        return;
    }
    for (int i = 0; i < int(tasks.size()); ++i)
        taskBits[tasks[i]] = 1u << i;
    trips.resize(1u << tasks.size());
    std::vector<std::vector<unsigned>> solveSingleLane(tasks.size());
    for (unsigned mask = 1; mask < trips.size(); ++mask) {
        if (mask % 1024 == 0 && Clock::now() >= deadline) return;
        Amount volume = problem.cargoCapacity, funds = problem.collateralBudget;
        bool fitsOneTrip = std::popcount(mask) <= problem.parcelLimit;
        for (unsigned bits = mask; bits && fitsOneTrip; bits &= bits - 1) {
            const auto& job = problem.tasks[tasks[std::countr_zero(bits)]];
            volume -= job.volume;
            if (problem.rollingCollateral) funds -= job.collateral;
            fitsOneTrip = volume >= 0 && funds >= 0;
        }
        // Every partition has exactly one batch containing the lowest set bit.
        auto& choices = solveSingleLane[std::countr_zero(mask)];
        if (fitsOneTrip) {
            choices.push_back(mask);
            trips[mask] = 1;
            continue;
        }
        int count = 1 + trips[mask & (mask - 1)];
        for (unsigned batch : choices) {
            if (count == 2) break;
            if ((batch & mask) == batch) count = std::min(count, 1 + trips[mask ^ batch]);
        }
        trips[mask] = std::uint8_t(count);
    }
}

CrossingLowerBound::CrossingLowerBound(const IndexedRouteProblem& problem,
                                       Clock::time_point deadline)
    : finishSystem(problem.finishSystem) {
    if (Clock::now() >= deadline) return;
    for (auto split : partitionJumpDistances(problem)) {
        PartitionTrips boundary{split, {}, {}};
        for (int direction : {0, 1}) {
            boundary.tripsByDirection[direction].precompute(problem, split, direction, deadline);
            if (Clock::now() >= deadline) return;
        }
        for (int i = 0; i < int(problem.tasks.size()); ++i)
            boundary.taskMasks.push_back({boundary.tripsByDirection[0].taskBits[i],
                                          boundary.tripsByDirection[1].taskBits[i],
                                          1u << split.sideOf(problem.tasks[i].delivery)});
        partitions.push_back(std::move(boundary));
    }
}
} // namespace courier
