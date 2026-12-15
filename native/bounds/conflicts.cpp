#include "model.hpp"
#include <numeric>
#include <set>

namespace courier {
namespace {
// Removing other parcels and flying directly only helps. Both pickup orders,
// each with three delivery orders, exhaust the possibilities for two jobs.
bool compatible(const Problem& p, const Job& a, const Job& b) {
    if (!p.rolling && (a.collateral > p.budget - p.reserved ||
                       b.collateral > p.budget - p.reserved - a.collateral))
        return false;
    bool together = p.parcels >= 2 && a.volume <= p.capacity - b.volume &&
                    (!p.rolling || a.collateral <= p.budget - b.collateral);
    auto fits = [&](const Job& first, const Job& second, int order) {
        auto arrival = [&](int from, int to, Amount time) {
            return time + Amount(p.distance[from][to]) * p.jump;
        };
        Amount start = arrival(0, first.pickup, 0);
        if (start > first.lastPickup) return false;
        int here = first.pickup;
        Amount time = start + p.service;
        auto drop = [&](const Job& job, Amount pickup) {
            time = arrival(here, job.delivery, time) + p.service;
            here = job.delivery;
            return time <= job.due + (p.rolling ? pickup : 0);
        };
        if (order == 0 && !drop(first, start)) return false;
        Amount next = arrival(here, second.pickup, time);
        if (next > second.lastPickup) return false;
        here = second.pickup;
        time = next + p.service;
        if (order == 1 && !drop(first, start)) return false;
        if (!drop(second, next)) return false;
        if (order == 2 && !drop(first, start)) return false;
        return time + Amount(p.home(here)) * p.jump <= p.horizon;
    };
    for (int order = 0; order < (together ? 3 : 1); ++order)
        if (fits(a, b, order) || fits(b, a, order)) return true;
    return false;
}
} // namespace

void TourModel::addConflicts(TourBound& result) {
    int n = int(p.jobs.size());
    std::vector<std::vector<bool>> adjacent(n, std::vector<bool>(n));
    std::vector<int> degree(n);
    for (int i = p.mandatory; i < n; ++i) {
        if (Clock::now() >= end) return;
        for (int j = i + 1; j < n; ++j) {
            if (compatible(p, p.jobs[i], p.jobs[j])) continue;
            adjacent[i][j] = adjacent[j][i] = true;
            ++degree[i];
            ++degree[j];
            ++result.pairs;
        }
    }
    if (!result.pairs) return;
    std::vector<int> order(n - p.mandatory);
    std::iota(order.begin(), order.end(), p.mandatory);
    std::stable_sort(order.begin(), order.end(),
                     [&](int a, int b) { return degree[a] > degree[b]; });
    // Cover incompatible pairs by at-most-one constraints. Uncovered edges
    // are still useful even when they belong to no larger clique.
    std::set<std::vector<int>> cliques;
    for (int i : order) {
        if (Clock::now() >= end) return;
        std::vector<int> group{i};
        for (int j : order)
            if (std::all_of(group.begin(), group.end(), [&](int k) { return adjacent[j][k]; }))
                group.push_back(j);
        if (group.size() > 2) {
            std::sort(group.begin(), group.end());
            cliques.insert(std::move(group));
        }
    }
    for (const auto& group : cliques) {
        std::vector<sat::BoolVar> choices;
        for (int i : group) {
            choices.push_back(selected[i]);
            for (int j : group)
                adjacent[i][j] = false;
        }
        model.AddAtMostOne(choices);
        ++result.cliques;
    }
    for (int i = p.mandatory; i < n; ++i)
        for (int j = i + 1; j < n; ++j)
            if (adjacent[i][j]) model.AddAtMostOne({selected[i], selected[j]});
}
} // namespace courier
