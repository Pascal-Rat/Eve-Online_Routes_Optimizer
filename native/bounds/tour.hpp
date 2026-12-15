#pragma once

#include "../problem.hpp"
#include <string>

namespace courier {
// A relaxed tour can suggest a manifest. Only replay can establish its reward.
struct TourBound {
    std::string status = "UNKNOWN";
    std::optional<Amount> ceiling;
    std::vector<int> proposal;
    double seconds = 0;
    Amount branches = 0, conflicts = 0;
    int systems = 0, pairs = 0, cliques = 0;
};

TourBound boundTour(const Problem& problem, const std::optional<Route>& incumbent, double seconds,
                    int seed, int workers, bool log, const Exclusions& rejected);
} // namespace courier
