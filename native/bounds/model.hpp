#pragma once

#include "tour.hpp"
#include <ortools/sat/cp_model.h>

namespace courier {
namespace sat = operations_research::sat;

// Every mandatory job has a true literal. Selection and travel
// constraints all use the same job indices as the native insertion search.
struct TourModel {
    const Problem& p;
    Clock::time_point end;
    sat::CpModelBuilder model;
    std::vector<sat::BoolVar> selected;
    sat::LinearExpr service, reward;

    TourModel(const Problem& problem, Clock::time_point deadline,
              const std::optional<Route>& incumbent);
    void addFlow();
    void addConflicts(TourBound& result);
};
} // namespace courier
