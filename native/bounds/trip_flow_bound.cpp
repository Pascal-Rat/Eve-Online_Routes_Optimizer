#include "trip_flow_model.hpp"
#include "../search_policy.hpp"
#include <ortools/sat/cp_model_solver.h>
#include <cmath>
#include <iostream>
#include <ortools/util/logging.h>

namespace courier {
TripFlowModel::TripFlowModel(const IndexedRouteProblem& problem, Clock::time_point deadline,
                             const std::optional<VisitSequence>& incumbent)
    : problem(problem), deadline(deadline) {
    std::vector<bool> inRoute(problem.tasks.size());
    if (incumbent) {
        for (int code : *incumbent) {
            if (!code || code < -int(problem.tasks.size()) || code > int(problem.tasks.size())) {
                throw std::invalid_argument("invalid incumbent visit");
            }
            int i = std::abs(code) - 1;
            inRoute[i] = true;
        }
    }
    sat::LinearExpr collateral;
    Amount rewardFloor = 0;
    for (int i = 0; i < int(problem.tasks.size()); ++i) {
        const auto& job = problem.tasks[i];
        auto choice = i < problem.mandatoryCount ? model.TrueVar() : model.NewBoolVar();
        selected.push_back(choice);
        if (job.kind == TaskKind::Waypoint) {
            continue;
        }
        if (incumbent && i >= problem.mandatoryCount) {
            model.AddHint(choice, inRoute[i]);
        }
        if (inRoute[i]) {
            rewardFloor += job.reward;
        }
        reward += job.reward * choice;
        serviceSeconds +=
            (job.kind == TaskKind::Aboard ? 1LL : 2LL) * problem.serviceSeconds * choice;
        if (!problem.rollingCollateral) {
            collateral += job.collateral * choice;
        }
    }
    if (!problem.rollingCollateral) {
        model.AddLessOrEqual(collateral, problem.collateralBudget);
    }
    if (incumbent) {
        model.AddGreaterOrEqual(reward, rewardFloor);
    }
    model.Maximize(reward);
}

TripFlowBound computeTripFlowBound(const IndexedRouteProblem& problem,
                                   const std::optional<VisitSequence>& incumbent, double seconds,
                                   int seed, int workers, bool log,
                                   const InfeasibleSelections& infeasibleSelections) {
    auto deadline = searchDeadline(seconds);
    TripFlowBound result;
    result.systems = int(problem.distance.size());
    if (tripFlowExclusion(problem) || Clock::now() >= deadline) {
        return result;
    }
    const Amount total = problem.totalReward();
    TripFlowModel flow(problem, deadline, incumbent);
    // A verified failed selection remains impossible with any extra jobs.
    for (const auto& group : infeasibleSelections) {
        std::vector<sat::BoolVar> omitted;
        for (int i : group) {
            if (i < problem.mandatoryCount || i >= int(problem.tasks.size())) {
                throw std::invalid_argument("invalid rejected job");
            }
            omitted.push_back(flow.selected[i].Not());
        }
        if (!omitted.empty()) {
            flow.model.AddBoolOr(omitted);
        }
    }
    flow.addContractConflicts(result);
    if (Clock::now() >= deadline) {
        return result;
    }
    flow.addTripConstraints();
    double remaining = std::chrono::duration<double>(deadline - Clock::now()).count();
    if (remaining <= 0) {
        return result;
    }
    sat::SatParameters params;
    params.set_max_time_in_seconds(remaining);
    params.set_num_search_workers(workers);
    params.set_linearization_level(2);
    params.set_random_seed(seed);
    params.set_log_search_progress(log);
    params.set_log_to_stdout(false);
    sat::Model solver;
    solver.Add(sat::NewSatParameters(params));
    if (log) {
        solver.GetOrCreate<operations_research::SolverLogger>()->AddInfoLoggingCallback(
            [](const std::string& message) { std::cerr << message << '\n'; });
    }
    // UNKNOWN can have a default zero even before a single bound was proved.
    solver.Add(sat::NewBestBoundCallback([&](double value) {
        if (std::isfinite(value) && value >= 0 && value <= double(total)) {
            result.ceiling = Amount(std::ceil(value));
        }
    }));
    auto answer = sat::SolveCpModel(flow.model.Build(), &solver);
    result.seconds = answer.wall_time();
    result.branches = answer.num_branches();
    result.conflicts = answer.num_conflicts();
    result.status = sat::CpSolverStatus_Name(answer.status());
    if (answer.status() == sat::CpSolverStatus::MODEL_INVALID) {
        throw std::invalid_argument("Invalid system tour: " + answer.solution_info());
    }
    if (answer.status() == sat::CpSolverStatus::OPTIMAL ||
        answer.status() == sat::CpSolverStatus::FEASIBLE) {
        for (int i = problem.mandatoryCount; i < int(problem.tasks.size()); ++i) {
            if (sat::SolutionBooleanValue(answer, flow.selected[i])) {
                result.proposedTaskIndices.push_back(i);
            }
        }
        Amount value = sat::SolutionIntegerValue(answer, flow.reward);
        result.ceiling = answer.status() == sat::CpSolverStatus::OPTIMAL
                             ? value
                             : std::max(value, Amount(std::ceil(answer.best_objective_bound())));
    }
    return result;
}
} // namespace courier
