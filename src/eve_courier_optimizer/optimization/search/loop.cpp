// Locked collateral, return to depot, no mandatory work or binding deadlines.
// Search reward-ordered sets. A separate feasibility search chooses the flying order.
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include <algorithm>
#include <array>
#include <bit>
#include <chrono>
#include <cstdint>
#include <numeric>
#include <stdexcept>
#include <vector>

namespace {
using Money = std::int64_t;
using Mask = std::uint32_t;
using Clock = std::chrono::steady_clock;
using Matrix = std::vector<std::vector<int>>;
using Jobs = std::vector<std::array<Money, 5>>;
struct Job {
    int pickup, delivery;
    Money volume, collateral, reward;
};

// The key packs two 28-bit sets and one 8-bit system index. A full table
// simply evicts older states. Only exact key matches within a query can prune.
constexpr int maxForced = 28;
struct Arrival {
    std::uint64_t key;
    std::uint64_t query;
    int jumps;
};
struct Interrupted {};

class Search {
    const Matrix &distance;
    std::vector<Job> jobs;
    const int horizon, jumpSeconds, servicePerJob, parcelLimit;
    const Money capacity;
    const Clock::time_point deadline;
    std::vector<Arrival> cache = std::vector<Arrival>(1 << 18);
    std::array<int, maxForced> forced{};
    std::array<Mask, 256> deliveries{};
    std::array<int, 2 * maxForced> path{};
    std::uint64_t query = 0, states = 0;
    int jumpLimit = 0;
    Money best = 0;
    std::vector<int> route;

    void checkTime() const {
        if (Clock::now() >= deadline) throw Interrupted{};
    }

    bool visit(int here, Mask waiting, Mask aboard, Money load, int jumps, int depth) {
        if (++states % 8192 == 0) checkTime();
        // All service time is reserved. Unloading now only releases capacity.
        for (Mask local = aboard & deliveries[here]; local; local &= local - 1) {
            const int i = std::countr_zero(local);
            aboard ^= 1u << i;
            load -= jobs[forced[i]].volume;
            path[depth++] = -1 - forced[i];
        }
        const auto &from = distance[here];
        if (!waiting && !aboard) return jumps + from[0] <= jumpLimit;
        const auto key = ((std::uint64_t(waiting) << maxForced | aboard) << 8) | here;
        auto &entry = cache[(key * 11400714819323198485ull) >> (64 - 18)];
        if (entry.query == query && entry.key == key && entry.jumps <= jumps) return false;
        entry = {key, query, jumps};

        const int room = jumpLimit - jumps;
        // Two parcels over half capacity cannot share a depot return. The
        // first outbound leg can save at most the current distance from home.
        int returns = 0;
        bool carryingHeavy = false;
        for (Mask bits = waiting | aboard; bits; bits &= bits - 1) {
            const int i = std::countr_zero(bits);
            const auto &job = jobs[forced[i]];
            const bool picked = aboard & (1u << i);
            const int a = job.pickup, b = job.delivery;
            const int travel = picked ? from[b] : from[a] + distance[a][b];
            if (travel + distance[b][0] > room) return false;
            if (b == 0 && job.volume > capacity / 2) {
                if (picked) carryingHeavy = true;
                else returns += 2 * distance[0][a];
            }
        }
        if (returns + (carryingHeavy ? from[0] : -from[0]) > room) return false;

        for (Mask bits = aboard; bits;) {
            const int to = jobs[forced[std::countr_zero(bits)]].delivery;
            bits &= ~deliveries[to];
            if (visit(to, waiting, aboard, load, jumps + from[to], depth)) return true;
        }
        if (std::popcount(aboard) >= parcelLimit) return false;
        for (Mask bits = waiting; bits; bits &= bits - 1) {
            const int i = std::countr_zero(bits);
            const auto &job = jobs[forced[i]];
            if (job.volume > capacity - load) continue;
            path[depth] = 1 + forced[i];
            if (visit(job.pickup, waiting ^ (1u << i), aboard | (1u << i),
                      load + job.volume, jumps + from[job.pickup], depth + 1)) return true;
        }
        return false;
    }

    bool fits(int count, int finalCount) {
        if (++query % 512 == 0) checkTime();
        if (servicePerJob * finalCount > horizon) return false;
        jumpLimit = (horizon - servicePerJob * finalCount) / jumpSeconds;
        deliveries.fill(0);
        for (int i = 0; i < count; ++i)
            deliveries[jobs[forced[i]].delivery] |= 1u << i;
        return visit(0, (1u << count) - 1, 0, 0, 0, 0);
    }

    void select(int count, const std::vector<int> &pool, Money reward, Money funds) {
        std::vector<Money> prefix{reward};
        for (int j : pool) prefix.push_back(prefix.back() + jobs[j].reward);
        Money available = reward;
        std::vector<int> kept;
        for (int i = 0; i < int(pool.size()); ++i) {
            if (available + (prefix.back() - prefix[i]) <= best) return;
            const int j = pool[i];
            const auto &job = jobs[j];
            if (job.collateral > funds) continue;
            // Minimum further jobs to beat best, assuming the largest prizes
            // are all available. Never count the candidate itself twice.
            auto needed = [&](Money target) {
                return int(std::upper_bound(prefix.begin(), prefix.end(), target) - prefix.begin());
            };
            const int others = needed(best - job.reward);
            const int extra = others <= i ? others + 1 : needed(best);
            // Dropping other parcels and shortcutting cannot increase travel.
            // If this projection fails, every winning extension containing j fails.
            if (count == maxForced) throw Interrupted{};
            forced[count] = j;
            if (!fits(count + 1, count + extra)) continue;
            if (reward + job.reward > best) {
                best = reward + job.reward;
                route.assign(path.begin(), path.begin() + 2 * (count + 1));
            }
            kept.push_back(j);
            available += job.reward;
        }
        for (auto it = kept.begin(); it != kept.end() && available > best; ++it) {
            forced[count] = *it;
            const auto &job = jobs[*it];
            select(count + 1, {it + 1, kept.end()}, reward + job.reward, funds - job.collateral);
            available -= job.reward;
        }
    }

  public:
    Search(const Matrix &d, const Jobs &input, int seconds, int jump, int service,
           Money cargo, int parcels, double allowance)
        : distance(d), horizon(seconds), jumpSeconds(jump), servicePerJob(service),
          parcelLimit(parcels), capacity(cargo),
          deadline(Clock::now() + std::chrono::duration_cast<Clock::duration>(
              std::chrono::duration<double>(allowance))) {
        const int n = int(d.size());
        if (d.empty() || d.size() > 256 || input.size() > 256 || horizon < 0 ||
            jump <= 0 || service < 0 || service > 2000000 || cargo < 0 || parcels < 0)
            throw std::invalid_argument("unsupported loop dimensions");
        for (const auto &row : d)
            if (row.size() != d.size()) throw std::invalid_argument("incomplete jump matrix");
        for (int i = 0; i < n; ++i)
            for (int j = 0; j < n; ++j) {
                if (d[i][j] < 0 || d[i][j] > 1000000 || d[i][j] != d[j][i] || (i == j && d[i][j]))
                    throw std::invalid_argument("invalid loop metric");
                for (int k = 0; k < n; ++k)
                    if (d[i][j] > d[i][k] + d[k][j])
                        throw std::invalid_argument("jump matrix violates triangle inequality");
            }
        Money remaining = Money(1) << 62;
        for (auto [a, b, v, c, r] : input) {
            if (a < 0 || b < 0 || a >= n || b >= n || v < 0 || c < 0 || r < 0 ||
                r > remaining || (!jobs.empty() && r > jobs.back().reward))
                throw std::invalid_argument("invalid or unsorted jobs");
            remaining -= r;
            jobs.push_back({int(a), int(b), v, c, r});
        }
    }

    auto run(Money funds) {
        std::vector<int> pool(jobs.size());
        std::iota(pool.begin(), pool.end(), 0);
        bool complete = false;
        try {
            checkTime();
            select(0, pool, 0, funds);
            checkTime();
            complete = true;
        } catch (const Interrupted &) {
            // Neither a timeout nor mask exhaustion supplies a proof.
        }
        return std::make_tuple(complete, best, route, states);
    }
};
} // namespace

PYBIND11_MODULE(_loop, module) {
    module.def("solve", [](const Matrix &d, const Jobs &jobs, int horizon, int jump,
                          int service, Money cargo, Money funds, int parcels, double seconds) {
        if (funds < 0 || !(seconds >= 0 && seconds <= 3600))
            throw std::invalid_argument("invalid search budget");
        pybind11::gil_scoped_release release;
        return Search(d, jobs, horizon, jump, service, cargo, parcels, seconds).run(funds);
    });
}
