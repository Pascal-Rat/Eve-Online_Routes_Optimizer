#pragma once

#include "indexed_route_problem.hpp"
#include <span>

namespace courier::itinerary {
struct BestRoute {
    Amount reward;
    std::optional<VisitSequence> visits;
    std::uint64_t states = 0;
    Clock::time_point deadline;
    void countState() {
        if (++states % 4096 == 0 && Clock::now() >= deadline) {
            throw SearchTimeout{};
        }
    }
};

void assignContracts(const IndexedRouteProblem& problem, std::span<const unsigned> visits, int legs,
                     int jobLimit, BestRoute& best);
} // namespace courier::itinerary
