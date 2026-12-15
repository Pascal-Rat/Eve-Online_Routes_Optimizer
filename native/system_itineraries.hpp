#pragma once

#include "indexed_route_problem.hpp"
#include <variant>

namespace courier {
// For dense return trips it can be cheaper to enumerate visits once and
// assign every contract to its possible rides. Otherwise report why we fell back.
using ItineraryAttempt = std::variant<RewardSearchResult, std::string>;
ItineraryAttempt searchSystemItineraries(const IndexedRouteProblem& problem, Amount rewardFloor,
                                         Clock::time_point deadline, int workers);
} // namespace courier
