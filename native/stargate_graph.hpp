#pragma once

#include <algorithm>
#include <cstdint>
#include <optional>
#include <unordered_map>
#include <vector>

namespace courier {
// Python supplies policy-filtered neighbors in EVE ID order. Keep that order
// when compressing the graph so equally short paths stay deterministic.
class StargateGraph {
    using Id = std::int64_t;
    std::unordered_map<Id, int> index;
    std::vector<Id> ids;
    std::vector<std::vector<int>> edges, incoming;

    std::vector<int> breadthFirstSearch(int start, int radius, int target = -1,
                                        std::vector<int>* parent = nullptr,
                                        bool reverse = false) const {
        const auto& neighbors = reverse ? incoming : edges;
        std::vector<int> hops(ids.size(), -1);
        std::vector<int> queue{start};
        queue.reserve(ids.size());
        hops[start] = 0;
        for (std::size_t head = 0; head < queue.size(); ++head) {
            int here = queue[head];
            if (hops[here] == radius || here == target) {
                break;
            }
            for (int next : neighbors[here]) {
                if (hops[next] >= 0) {
                    continue;
                }
                hops[next] = hops[here] + 1;
                if (parent) {
                    (*parent)[next] = here;
                }
                if (next == target) {
                    return hops;
                }
                queue.push_back(next);
            }
        }
        return hops;
    }

  public:
    explicit StargateGraph(const std::unordered_map<Id, std::vector<Id>>& graph) {
        edges.resize(graph.size());
        incoming.resize(graph.size());
        for (const auto& [id, _] : graph) {
            index.emplace(id, int(ids.size()));
            ids.push_back(id);
        }
        for (const auto& [id, neighbors] : graph) {
            int source = index.at(id);
            for (auto neighbor : neighbors) {
                int target = index.at(neighbor);
                edges[source].push_back(target);
                incoming[target].push_back(source);
            }
        }
    }

    std::unordered_map<Id, int> jumpDistances(Id source, const std::vector<Id>& targets,
                                              bool reverse) const {
        std::unordered_map<Id, int> result;
        if (!index.contains(source) || targets.empty()) {
            return result;
        }
        auto hops = breadthFirstSearch(index.at(source), int(ids.size()), -1, nullptr, reverse);
        for (auto id : targets) {
            auto it = index.find(id);
            if (it != index.end() && hops[it->second] >= 0) {
                result[id] = hops[it->second];
            }
        }
        return result;
    }

    std::vector<Id> reachableSystems(Id source, int radius) const {
        if (!index.contains(source)) {
            return {};
        }
        auto hops = breadthFirstSearch(index.at(source), radius);
        std::vector<Id> result;
        for (std::size_t i = 0; i < ids.size(); ++i) {
            if (hops[i] >= 0) {
                result.push_back(ids[i]);
            }
        }
        return result;
    }

    std::optional<std::vector<Id>> shortestPath(Id source, Id destination) const {
        if (!index.contains(source) || !index.contains(destination)) {
            return std::nullopt;
        }
        int start = index.at(source), target = index.at(destination);
        std::vector<int> parent(ids.size(), -1);
        auto hops = breadthFirstSearch(start, int(ids.size()), target, &parent);
        if (hops[target] < 0) {
            return std::nullopt;
        }
        std::vector<Id> result;
        for (int i = target; i >= 0; i = parent[i]) {
            result.push_back(ids[i]);
        }
        std::reverse(result.begin(), result.end());
        return result;
    }
};
} // namespace courier
