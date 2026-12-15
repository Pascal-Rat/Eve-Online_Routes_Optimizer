#include "crossings.hpp"

namespace courier {
std::vector<Split> splitDistances(const Problem& p) {
    // Enumerate each partition once, keeping the start on side zero.
    // The limit bounds preprocessing work, never the number of eligible tasks.
    const int n = int(p.distance.size());
    if (!p.symmetric || n > Split::maxSystems) return {};
    Matrix residual = p.distance;
    for (auto& row : residual)
        for (auto& value : row)
            value *= 2;
    std::vector<Split> result;
    for (;;) {
        int bestScore = 0;
        Split best{};
        for (unsigned mask = 2; mask < (1u << n); mask += 2) {
            Split cut{mask, 2000000};
            // Preserve the triangle inequality after subtracting the charge.
            // A detour across this cut and back pays twice.
            for (int a = 0; a < n && cut.weight; ++a)
                for (int b = 0; b < n && cut.weight; ++b) {
                    if (cut.side(a) == cut.side(b)) continue;
                    for (int c = a; c < n; ++c) {
                        if (cut.side(a) != cut.side(c)) continue;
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
                if (best.side(i) != best.side(j)) residual[i][j] -= best.weight;
    }
}

void Packing::build(const Problem& p, Split split, int side, Clock::time_point end) {
    bit.resize(p.jobs.size());
    std::vector<int> jobs;
    for (int i = 0; i < int(p.jobs.size()); ++i) {
        const auto& job = p.jobs[i];
        int from = job.kind == Kind::Aboard ? 0 : job.pickup;
        if (split.side(from) == side && split.side(job.delivery) != side) jobs.push_back(i);
    }
    if (jobs.size() > maxItems) {
        trips.clear();
        // These parcels cannot share a trip with one another. Each
        // contributes one to the count instead of a distinct mask bit.
        for (int i : jobs)
            bit[i] = p.parcels == 1 || p.jobs[i].volume > p.capacity / 2;
        return;
    }
    for (int i = 0; i < int(jobs.size()); ++i)
        bit[jobs[i]] = 1u << i;
    trips.resize(1u << jobs.size());
    std::vector<std::vector<unsigned>> batches(jobs.size());
    for (unsigned mask = 1; mask < trips.size(); ++mask) {
        if (mask % 1024 == 0 && Clock::now() >= end) return;
        Amount volume = p.capacity, funds = p.budget;
        bool fits = std::popcount(mask) <= p.parcels;
        for (unsigned bits = mask; bits && fits; bits &= bits - 1) {
            const auto& job = p.jobs[jobs[std::countr_zero(bits)]];
            volume -= job.volume;
            if (p.rolling) funds -= job.collateral;
            fits = volume >= 0 && funds >= 0;
        }
        // Every partition has exactly one batch containing the lowest set bit.
        auto& choices = batches[std::countr_zero(mask)];
        if (fits) {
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

Crossings::Crossings(const Problem& p, Clock::time_point end) : finish(p.finish) {
    if (Clock::now() >= end) return;
    for (auto split : splitDistances(p)) {
        Boundary boundary{split, {}, {}};
        for (int side : {0, 1}) {
            boundary.loads[side].build(p, split, side, end);
            if (Clock::now() >= end) return;
        }
        for (int i = 0; i < int(p.jobs.size()); ++i)
            boundary.parcels.push_back({boundary.loads[0].bit[i], boundary.loads[1].bit[i],
                                        1u << split.side(p.jobs[i].delivery)});
        boundaries.push_back(std::move(boundary));
    }
}
} // namespace courier
