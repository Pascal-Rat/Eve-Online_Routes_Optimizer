#pragma once

#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <optional>
#include <stdexcept>
#include <tuple>
#include <utility>
#include <vector>

namespace courier {
using Amount = std::int64_t;
using Clock = std::chrono::steady_clock;
using Matrix = std::vector<std::vector<int>>;
// One-based job numbers. Positive picks up (or visits a waypoint), negative delivers.
using Route = std::vector<int>;
using Result = std::tuple<bool, Amount, std::optional<Route>, std::uint64_t>;
using Exclusions = std::vector<std::vector<int>>;
using Selection = std::pair<Amount, std::vector<int>>;
using Refinement = std::pair<bool, std::optional<Route>>;
using Row = std::array<Amount, 8>;

enum class Kind : std::uint8_t { Optional, Accepted, Aboard, Waypoint };

struct Job {
    int pickup, delivery;
    Amount volume, collateral, reward;
    Amount lastPickup, due;
    Kind kind;
};

struct Problem {
    Matrix distance;
    int finish, horizon, jump, service, parcels;
    Amount capacity, budget;
    bool rolling;
    std::vector<Job> jobs;
    int mandatory = 0;
    Amount committed = 0, reserved = 0, initialLoad = 0;
    int initialCount = 0;
    bool relativeWindows = false, symmetric = true;

    Problem(Matrix matrix, const std::vector<Row>& rows, int finish, int horizon, int jump,
            int service, int parcels, Amount capacity, Amount budget, bool rolling);

    int home(int system) const { return finish < 0 ? 0 : distance[system][finish]; }
    bool acceptedAtPickup(const Job& job) const { return rolling && job.kind == Kind::Optional; }

    std::optional<Result> batches(Amount floor, double seconds) const;
    std::optional<Selection> collateralBound(double seconds) const;
    std::pair<Result, Exclusions> exact(Amount floor, double seconds) const;
    Refinement shorten(const std::vector<int>& selected, int jumps, double seconds) const;
    std::optional<Route> construct(const std::vector<int>& ranked, double seconds) const;
    std::optional<Route> repair(const Route& seed, const std::vector<int>& preferred,
                                Amount ceiling, unsigned randomSeed, double seconds) const;
};

inline Clock::time_point deadline(double seconds) {
    if (!(seconds >= 0 && seconds <= 86400)) throw std::invalid_argument("invalid search time");
    return Clock::now() +
           std::chrono::duration_cast<Clock::duration>(std::chrono::duration<double>(seconds));
}
} // namespace courier
