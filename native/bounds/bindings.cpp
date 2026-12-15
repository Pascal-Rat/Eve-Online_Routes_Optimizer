#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include "tour.hpp"
#include <ortools/base/version.h>

namespace py = pybind11;
using namespace courier;

PYBIND11_MODULE(_bounds, module) {
    module.attr("version") = operations_research::OrToolsVersionString();
    py::class_<TourBound>(module, "TourBound")
        .def_readonly("status_name", &TourBound::status)
        .def_readonly("upper_bound_units", &TourBound::ceiling)
        .def_readonly("proposal", &TourBound::proposal)
        .def_readonly("wall_time_seconds", &TourBound::seconds)
        .def_readonly("branches", &TourBound::branches)
        .def_readonly("conflicts", &TourBound::conflicts)
        .def_readonly("routed_systems", &TourBound::systems)
        .def_readonly("pairs", &TourBound::pairs)
        .def_readonly("cliques", &TourBound::cliques);
    module.def("bound_tour", &boundTour, py::call_guard<py::gil_scoped_release>());
}
