#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include "trip_flow_bound.hpp"
#include <ortools/base/version.h>

namespace py = pybind11;
using namespace courier;

PYBIND11_MODULE(_bounds, module) {
    module.attr("version") = operations_research::OrToolsVersionString();
    py::class_<TripFlowBound>(module, "TripFlowBound")
        .def_readonly("status_name", &TripFlowBound::status)
        .def_readonly("upper_bound_units", &TripFlowBound::ceiling)
        .def_readonly("proposed_task_indices", &TripFlowBound::proposedTaskIndices)
        .def_readonly("wall_time_seconds", &TripFlowBound::seconds)
        .def_readonly("branches", &TripFlowBound::branches)
        .def_readonly("conflicts", &TripFlowBound::conflicts)
        .def_readonly("routed_systems", &TripFlowBound::systems)
        .def_readonly("pairs", &TripFlowBound::pairs)
        .def_readonly("cliques", &TripFlowBound::cliques);
    module.def("compute_trip_flow_bound", &computeTripFlowBound,
               py::call_guard<py::gil_scoped_release>());
}
