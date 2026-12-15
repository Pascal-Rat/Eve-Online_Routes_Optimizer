// Python must set its feature macros before the standard library includes system headers.
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include "search_policy.hpp"
#include "stargate_graph.hpp"

namespace py = pybind11;
using namespace courier;
using Release = py::call_guard<py::gil_scoped_release>;

PYBIND11_MODULE(_native, module) {
    module.attr("ortools_version") = COURIER_ORTOOLS_VERSION;
    py::class_<RewardSearchResult>(module, "RewardSearchResult")
        .def_readonly("complete", &RewardSearchResult::complete)
        .def_readonly("reward", &RewardSearchResult::reward)
        .def_readonly("route", &RewardSearchResult::route)
        .def_readonly("explored_states", &RewardSearchResult::exploredStates);
    py::enum_<ExactStrategy>(module, "ExactStrategy")
        .value("SYSTEM_VISITS", ExactStrategy::SystemVisits)
        .value("CONTRACT_SELECTION", ExactStrategy::ContractSelection);
    py::class_<ExactSearchResult>(module, "ExactSearchResult")
        .def_readonly("search", &ExactSearchResult::search)
        .def_readonly("infeasible_selections", &ExactSearchResult::infeasibleSelections)
        .def_readonly("strategy", &ExactSearchResult::strategy)
        .def_readonly("fallback_reason", &ExactSearchResult::fallbackReason);
    py::class_<CollateralBound>(module, "CollateralBound")
        .def_readonly("upper_bound", &CollateralBound::upperBound)
        .def_readonly("proposed_tasks", &CollateralBound::proposedTasks);
    py::class_<RouteRefinement>(module, "RouteRefinement")
        .def_readonly("complete", &RouteRefinement::complete)
        .def_readonly("route", &RouteRefinement::route);
    py::class_<StargateGraph>(module, "StargateGraph")
        .def(py::init<const std::unordered_map<std::int64_t, std::vector<std::int64_t>>&>(),
             Release())
        .def("jump_distances", &StargateGraph::jumpDistances, py::arg("source"), py::arg("targets"),
             py::arg("reverse") = false, Release())
        .def("shortest_path", &StargateGraph::shortestPath, Release())
        .def("reachable_systems", &StargateGraph::reachableSystems, Release());
    py::class_<IndexedRouteProblem>(module, "IndexedRouteProblem")
        .def(py::init<JumpMatrix, const std::vector<TaskRow>&, int, int, int, int, int, Amount,
                      Amount, bool>(),
             py::kw_only(), py::arg("jump_distances"), py::arg("tasks"), py::arg("finish_system"),
             py::arg("horizon_seconds"), py::arg("seconds_per_jump"), py::arg("service_seconds"),
             py::arg("parcel_limit"), py::arg("cargo_capacity"), py::arg("collateral_budget"),
             py::arg("rolling_collateral"), Release())
        .def_property_readonly("trip_flow_skip_reason",
                               [](const IndexedRouteProblem& p) -> std::optional<std::string> {
                                   if (auto skip = tripFlowExclusion(p)) {
                                       return skip->reason;
                                   }
                                   return std::nullopt;
                               })
        .def("solve_single_lane", &IndexedRouteProblem::solveSingleLane, Release())
        .def("compute_collateral_bound", &IndexedRouteProblem::computeCollateralBound, Release())
        .def("maximize_reward", &IndexedRouteProblem::maximizeReward, py::arg("reward_floor"),
             py::arg("seconds"), py::arg("workers") = 1, Release())
        .def("minimize_manifest_jumps", &IndexedRouteProblem::minimizeManifestJumps, Release())
        .def("build_initial_route", &IndexedRouteProblem::buildInitialRoute, Release())
        .def("improve_route", &IndexedRouteProblem::improveRoute, Release());
}
