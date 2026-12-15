#pragma once

#include "../indexed_route_problem.hpp"
#include <string>

namespace courier {
// A relaxed tour can suggest a manifest. Only replay can establish its reward.
struct TripFlowBound {
    std::string status = "UNKNOWN";
    std::optional<Amount> ceiling;
    std::vector<int> proposedTaskIndices;
    double seconds = 0;
    Amount branches = 0, conflicts = 0;
    int systems = 0, pairs = 0, cliques = 0;
};

TripFlowBound computeTripFlowBound(const IndexedRouteProblem& problem,
                                   const std::optional<VisitSequence>& incumbent, double seconds,
                                   int seed, int workers, bool log,
                                   const InfeasibleSelections& infeasibleSelections);
} // namespace courier
