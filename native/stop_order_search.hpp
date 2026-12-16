#pragma once

#include "crossing_lower_bound.hpp"

namespace courier {
// A cached arrival can only dominate an identical state for the same manifest.
class ArrivalCache {
    struct Entry {
        std::uint64_t key, query;
        int jumps;
    };
    std::vector<Entry> table;
    int bits = 12;
    std::uint64_t query = 0, collisions = 0;
    bool enabled = false;

  public:
    void startManifest(int taskCount);
    bool seenAtNoGreaterCost(int system, std::uint64_t waiting, std::uint64_t onBoard, int jumps);
};

// One bit per manifest entry. The cache uses a packed key for small manifests,
// while the actual visit search can always grow to another word.
class TaskSet {
    std::vector<std::uint64_t> words;
    int size = 0;

  public:
    void reset(int count);
    void flip(int i);
    int nextSetBit(int start) const;

    template <class Visit> void forEach(Visit visit) const {
        for (int i = 0; i < int(words.size()); ++i) {
            for (auto bits = words[i]; bits; bits &= bits - 1) {
                visit(64 * i + std::countr_zero(bits));
            }
        }
    }

    int count() const { return size; }
    std::uint64_t firstWord() const { return words.front(); }
};

class StopOrderSearch {
    struct StopState {
        int system, jumps;
        Amount elapsed, load, locked;
        // Try deliveries first, then pickups. Each half uses manifest order.
        int nextAction = 0;
        int chosenAction = 0;
    };

    const IndexedRouteProblem& problem;
    Clock::time_point deadline;
    const CrossingLowerBound& crossings;
    ArrivalCache arrivals;
    TaskSet waiting, onBoard;
    // One bit for the preceding interchangeable pickup, for single-word sets.
    std::array<std::uint64_t, 64> previousPickup{};
    std::vector<StopState> stack;
    std::vector<Amount> pickupTimes;
    std::span<const int> manifest;
    bool hasDeadlines = false;
    int jumpLimit = 0;

    const RouteTask& taskAt(int i) const { return problem.tasks[manifest[i]]; }
    void indexEquivalentPickups();
    bool canConnectStops(int system, int budget) const;
    bool canReachRemainingStops(const StopState& current) const;
    bool prepareVisitChoices(StopState& current);
    bool tryNextVisit(StopState& current, StopState& next);
    void applyOrUndoVisit(int chosenAction);

  public:
    std::uint64_t states = 0;
    int routeJumps = 0;
    VisitSequence route;
    StopOrderSearch(const IndexedRouteProblem& problem, Clock::time_point deadline,
                    const CrossingLowerBound& bounds)
        : problem(problem), deadline(deadline), crossings(bounds) {}
    bool findFeasibleOrder(std::span<const int> tasks, int maxJumps);
};
} // namespace courier
