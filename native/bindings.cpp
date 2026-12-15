// Python must set its feature macros before the standard library includes system headers.
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include "problem.hpp"
#include <unordered_map>

namespace py = pybind11;
using namespace courier;
using Release = py::call_guard<py::gil_scoped_release>;

// The Python graph has already applied the pilot's security and avoidance policy.
// Compress EVE IDs once per policy. Only distances cross this boundary, never gate paths.
class Gates {
    using Id = std::int64_t;
    std::unordered_map<Id, int> index;
    Matrix edges;

  public:
    explicit Gates(const std::unordered_map<Id, std::vector<Id>>& graph) {
        edges.resize(graph.size());
        for (const auto& [id, _] : graph)
            index.emplace(id, int(index.size()));
        for (const auto& [id, neighbors] : graph) {
            auto& out = edges[index.at(id)];
            for (auto neighbor : neighbors)
                out.push_back(index.at(neighbor));
        }
    }

    std::unordered_map<Id, int> distances(Id source, const std::vector<Id>& targets) const {
        std::unordered_map<Id, int> result;
        if (!index.contains(source)) return result;
        std::vector<int> hops(edges.size(), -1);
        std::vector<int> queue{index.at(source)};
        queue.reserve(edges.size());
        hops[queue.front()] = 0;
        for (size_t head = 0; head < queue.size(); ++head) {
            int here = queue[head];
            for (auto next : edges[here]) {
                if (hops[next] >= 0) continue;
                hops[next] = hops[here] + 1;
                queue.push_back(next);
            }
        }
        for (auto id : targets) {
            auto it = index.find(id);
            if (it != index.end() && hops[it->second] >= 0) result[id] = hops[it->second];
        }
        return result;
    }
};

PYBIND11_MODULE(_native, module) {
    py::class_<Gates>(module, "Gates")
        .def(py::init<const std::unordered_map<std::int64_t, std::vector<std::int64_t>>&>(),
             Release())
        .def("distances", &Gates::distances, Release());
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
