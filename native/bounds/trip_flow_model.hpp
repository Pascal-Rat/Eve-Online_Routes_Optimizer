#pragma once

#include "trip_flow_bound.hpp"
#include <ortools/sat/cp_model.h>

namespace courier {
namespace sat = operations_research::sat;

// Every mandatory job has a true literal. Selection and travel
// constraints all use the same job indices as the native insertion search.
struct TripFlowModel {
    const IndexedRouteProblem& problem;
    Clock::time_point deadline;
    sat::CpModelBuilder model;
    std::vector<sat::BoolVar> selected;
    sat::LinearExpr serviceSeconds, reward;

    TripFlowModel(const IndexedRouteProblem& problem, Clock::time_point deadline,
                  const std::optional<VisitSequence>& incumbent);
    void addTripConstraints();
    void addContractConflicts(TripFlowBound& result);
};
} // namespace courier
