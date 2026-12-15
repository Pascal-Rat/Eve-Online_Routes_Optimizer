#pragma once

#include "indexed_route_problem.hpp"

namespace courier {
// For dense return trips it can be cheaper to enumerate visits once and
// assign every contract to its possible rides. nullopt selects manifest search.
std::optional<RewardSearchResult> searchSystemItineraries(const IndexedRouteProblem& problem,
                                                          Amount rewardFloor,
                                                          Clock::time_point deadline, int workers);
} // namespace courier
