#include "model.hpp"
#include <ortools/sat/cp_model_solver.h>
#include <cmath>
#include <iostream>
#include <ortools/util/logging.h>

namespace courier {
TourModel::TourModel(const Problem& problem, Clock::time_point deadline,
                     const std::optional<Route>& incumbent)
    : p(problem), end(deadline), taken(p.jobs.size()) {
    if (incumbent) {
        stops.push_back(0);
        for (int code : *incumbent) {
            if (!code || code < -int(p.jobs.size()) || code > int(p.jobs.size()))
                throw std::invalid_argument("invalid incumbent visit");
            int i = std::abs(code) - 1;
            taken[i] = true;
            stops.push_back(code > 0 ? p.jobs[i].pickup : p.jobs[i].delivery);
        }
        if (p.finish >= 0) stops.push_back(p.finish);
    }
    sat::LinearExpr collateral;
    Amount floor = 0;
    for (int i = 0; i < int(p.jobs.size()); ++i) {
        const auto& job = p.jobs[i];
        auto choice = i < p.mandatory ? model.TrueVar() : model.NewBoolVar();
        selected.push_back(choice);
        if (job.kind == Kind::Waypoint) continue;
        if (incumbent && i >= p.mandatory) model.AddHint(choice, taken[i]);
        if (taken[i]) floor += job.reward;
        reward += job.reward * choice;
        service += (job.kind == Kind::Aboard ? 1LL : 2LL) * p.service * choice;
        if (!p.rolling) collateral += job.collateral * choice;
    }
    if (!p.rolling) model.AddLessOrEqual(collateral, p.budget);
    if (incumbent) model.AddGreaterOrEqual(reward, floor);
    model.Maximize(reward);
}

void TourModel::addCircuit() {
    // Shortcut repeat visits, keeping one node per system. A separate terminal
    // represents either a fixed finish (possibly home) or a free open finish.
    const int terminal = int(p.distance.size());
    std::vector<std::vector<sat::BoolVar>> incident(terminal);
    for (int i = 0; i < int(p.jobs.size()); ++i) {
        const auto& job = p.jobs[i];
        incident[job.pickup].push_back(selected[i]);
        if (job.pickup != job.delivery) incident[job.delivery].push_back(selected[i]);
    }
    std::vector<int> nodes{0};
    std::vector<int> successor(terminal, -1);
    int last = 0;
    for (int stop : stops) {
        if (stop == 0 || stop == p.finish || last == stop || successor[stop] >= 0) continue;
        successor[last] = stop;
        last = stop;
    }
    successor[last] = terminal;
    // Keep dense node numbers even if the finish is internal to the distance matrix.
    auto circuit = model.AddCircuitConstraint();
    circuit.AddArc(1, 0, model.TrueVar());
    for (int i = 1; i < terminal; ++i) {
        if (i == p.finish) continue;
        auto used = model.NewBoolVar();
        for (auto job : incident[i])
            model.AddImplication(job, used);
        model.AddLessOrEqual(used, sat::LinearExpr::Sum(incident[i]));
        if (!stops.empty()) model.AddHint(used, successor[i] >= 0);
        int node = int(nodes.size()) + 1;
        circuit.AddArc(node, node, used.Not());
        nodes.push_back(i);
    }
    nodes.insert(nodes.begin() + 1, terminal);
    sat::LinearExpr elapsed = service;
    for (int u = 0; u < int(nodes.size()); ++u) {
        if (u == 1) continue;
        if (Clock::now() >= end) return;
        for (int v = 1; v < int(nodes.size()); ++v) {
            if (u == v) continue;
            auto edge = model.NewBoolVar();
            circuit.AddArc(u, v, edge);
            if (!stops.empty()) model.AddHint(edge, successor[nodes[u]] == nodes[v]);
            int jumps = v == 1 ? p.home(nodes[u]) : p.distance[nodes[u]][nodes[v]];
            elapsed += Amount(jumps) * p.jump * edge;
        }
    }
    model.AddLessOrEqual(elapsed, p.horizon);
}

TourBound boundTour(const Problem& p, const std::optional<Route>& incumbent, double seconds,
                    int seed, int workers, bool log) {
    auto end = deadline(seconds);
    TourBound result;
    result.systems = int(p.distance.size());
    // CP-SAT reports bounds as doubles. Decline an optional relaxation when
    // its objective cannot be represented exactly or its circuit is too large.
    Amount total = 0;
    for (auto& job : p.jobs)
        total += job.reward;
    if (total >= (Amount{1} << 53) || result.systems > 256 || p.jobs.size() > 1024 ||
        Clock::now() >= end)
        return result;
    TourModel tour(p, end, incumbent);
    tour.addConflicts(result);
    if (Clock::now() >= end) return result;
    tour.addCircuit();
    if (Clock::now() >= end) return result;
    tour.addTransport();
    double remaining = std::chrono::duration<double>(end - Clock::now()).count();
    if (remaining <= 0) return result;
    sat::SatParameters params;
    params.set_max_time_in_seconds(remaining);
    params.set_num_search_workers(workers);
    params.set_linearization_level(2);
    params.set_random_seed(seed);
    params.set_log_search_progress(log);
    params.set_log_to_stdout(false);
    sat::Model solver;
    solver.Add(sat::NewSatParameters(params));
    if (log)
        solver.GetOrCreate<operations_research::SolverLogger>()->AddInfoLoggingCallback(
            [](const std::string& message) { std::cerr << message << '\n'; });
    // UNKNOWN can have a default zero even before a single bound was proved.
    solver.Add(sat::NewBestBoundCallback([&](double value) {
        if (std::isfinite(value) && value >= 0 && value <= double(total))
            result.ceiling = Amount(std::ceil(value));
    }));
    auto answer = sat::SolveCpModel(tour.model.Build(), &solver);
    result.seconds = answer.wall_time();
    result.branches = answer.num_branches();
    result.conflicts = answer.num_conflicts();
    result.status = sat::CpSolverStatus_Name(answer.status());
    if (answer.status() == sat::CpSolverStatus::MODEL_INVALID)
        throw std::invalid_argument("Invalid system tour: " + answer.solution_info());
    if (answer.status() == sat::CpSolverStatus::OPTIMAL ||
        answer.status() == sat::CpSolverStatus::FEASIBLE) {
        for (int i = p.mandatory; i < int(p.jobs.size()); ++i)
            if (sat::SolutionBooleanValue(answer, tour.selected[i])) result.proposal.push_back(i);
        Amount value = sat::SolutionIntegerValue(answer, tour.reward);
        result.ceiling = answer.status() == sat::CpSolverStatus::OPTIMAL
                             ? value
                             : std::max(value, Amount(std::ceil(answer.best_objective_bound())));
    }
    return result;
}
} // namespace courier
