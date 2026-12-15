// Python must set its feature macros before the standard library includes system headers.
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include "problem.hpp"
#include "gates.hpp"

namespace py = pybind11;
using namespace courier;
using Release = py::call_guard<py::gil_scoped_release>;

PYBIND11_MODULE(_native, module) {
    module.attr("ortools_version") = COURIER_ORTOOLS_VERSION;
    py::class_<Gates>(module, "Gates")
        .def(py::init<const std::unordered_map<std::int64_t, std::vector<std::int64_t>>&>(),
             Release())
        .def("distances", &Gates::distances, Release())
        .def("path", &Gates::path, Release())
        .def("reachable", &Gates::reachable, Release());
    py::class_<Problem>(module, "Problem")
        .def_property_readonly("max_tasks", [](const Problem&) { return Problem::maxTasks; })
        .def(py::init<Matrix, const std::vector<Row>&, int, int, int, int, int, Amount, Amount,
                      bool>(),
             py::kw_only(), py::arg("distance"), py::arg("jobs"), py::arg("finish"),
             py::arg("horizon"), py::arg("jump"), py::arg("service"), py::arg("parcels"),
             py::arg("cargo"), py::arg("collateral"), py::arg("rolling"), Release())
        .def("batches", &Problem::batches, Release())
        .def("collateral_bound", &Problem::collateralBound, Release())
        .def("exact", &Problem::exact, Release())
        .def("shorten", &Problem::shorten, Release())
        .def("construct", &Problem::construct, Release())
        .def("repair", &Problem::repair, Release());
}
