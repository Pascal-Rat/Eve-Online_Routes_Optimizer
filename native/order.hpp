#pragma once

#include "crossings.hpp"
#include <limits>

namespace courier {
// A cached arrival can only dominate an identical state for the same manifest.
class Arrivals {
    struct Entry {
        std::uint64_t key, query;
        int jumps;
    };
    std::vector<Entry> table;
    int bits = 12;
    std::uint64_t query = 0, collisions = 0;
    bool enabled = false;

  public:
    void reset(int tasks);
    bool dominates(int system, std::uint64_t waiting, std::uint64_t aboard, int jumps);
};

// One bit per manifest entry. The cache uses a packed key for small manifests,
// while the actual visit search can always grow to another word.
class Tasks {
    std::vector<std::uint64_t> words;
    int size = 0;

  public:
    void reset(int count);
    void toggle(int i);
    int next(int start) const;
    int count() const { return size; }
    std::uint64_t first() const { return words.front(); }
};

struct Interrupted {};

class StopOrder {
    struct Frame {
        int here, jumps;
        Amount elapsed, load, locked;
        int cursor = 0;
        int action = 0;
    };

    const Problem& p;
    Clock::time_point end;
    const Crossings& crossings;
    Arrivals arrivals;
    Tasks waiting, aboard;
    std::vector<Frame> stack;
    std::vector<Amount> accepted;
    std::span<const int> manifest;
    bool timed = false;
    int jumpLimit = 0;

    const Job& job(int i) const { return p.jobs[manifest[i]]; }
    bool reachable(const Frame& at) const;
    bool enter(Frame& at);
    bool advance(Frame& at, Frame& next);
    void toggle(int action);

  public:
    std::uint64_t states = 0;
    int jumpsUsed = 0;
    Route route;
    StopOrder(const Problem& problem, Clock::time_point deadline, const Crossings& bounds)
        : p(problem), end(deadline), crossings(bounds) {}
    bool fits(std::span<const int> jobs, int maxJumps);
};
} // namespace courier
