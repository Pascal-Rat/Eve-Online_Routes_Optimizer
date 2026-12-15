#pragma once

#include "search_policy.hpp"
#include <variant>

namespace courier {
// For dense return trips it can be cheaper to enumerate visits once and
// assign every contract to its possible rides. Otherwise report why we fell back.
using ItineraryAttempt = std::variant<RewardSearchResult, Skip>;
ItineraryAttempt searchSystemItineraries(const IndexedRouteProblem& problem, Amount rewardFloor,
                                         Clock::time_point deadline, int workers);
} // namespace courier
