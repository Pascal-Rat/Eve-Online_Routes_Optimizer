#pragma once

#include "tour.hpp"
#include <ortools/sat/cp_model.h>

namespace courier {
namespace sat = operations_research::sat;

// Every mandatory job has a true literal. Selection, transport and circuit
// constraints all use the same job indices as the native insertion search.
struct TourModel {
    const Problem& p;
    Clock::time_point end;
    sat::CpModelBuilder model;
    std::vector<sat::BoolVar> selected;
    sat::LinearExpr service, reward;
    std::vector<int> stops;
    std::vector<bool> taken;

    TourModel(const Problem& problem, Clock::time_point deadline,
              const std::optional<Route>& incumbent);
    void addCircuit();
    void addConflicts(TourBound& result);
    void addTransport();
};
} // namespace courier
