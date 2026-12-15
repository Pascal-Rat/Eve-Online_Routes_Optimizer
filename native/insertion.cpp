#include "problem.hpp"
#include <cmath>
#include <numeric>
#include <random>
#include <utility>

namespace courier {
namespace {
struct Gap {
    int from, to;
    Amount load, locked, elapsed;
    int count;
};
struct Candidate {
    Route route;
    Amount reward = -1;
    Amount duration = 0;
    bool beats(const Candidate& other) const {
        return reward > other.reward || (reward == other.reward && duration < other.duration);
    }
};

// Construction and repair share one insertion scan. Rebuild the schedule only after
// accepting a pair of slots, and reuse storage across thousands of local moves.
class Builder {
    const Problem& p;
    const Clock::time_point end;
    std::mt19937 rng;
    std::vector<Gap> gaps;
    std::vector<Amount> pickedAt;
    std::vector<bool> present;
    Amount available = 0;
    Candidate best;

    double random() { return rng() / 4294967296.0; }
    int distance(int a, int b) const { return b < 0 ? 0 : p.distance[a][b]; }
    Route base() const {
        Route route;
        for (int i = 0; i < p.mandatory; ++i) {
            auto kind = p.jobs[i].kind;
            if (kind == Kind::Waypoint) continue;
            if (kind == Kind::Accepted) route.push_back(1 + i);
            route.push_back(-1 - i);
        }
        for (int i = 0; i < p.mandatory; ++i)
            if (p.jobs[i].kind == Kind::Waypoint) route.push_back(1 + i);
        return route;
    }

    bool schedule(Candidate& candidate) {
        int here = 0, count = p.initialCount;
        Amount elapsed = 0, load = p.initialLoad, locked = p.reserved;
        available = p.budget - p.reserved;
        candidate.reward = p.committed;
        gaps.clear();
        std::fill(present.begin(), present.end(), false);
        for (int code : candidate.route) {
            int i = std::abs(code) - 1;
            const auto& job = p.jobs[i];
            int there = code > 0 ? job.pickup : job.delivery;
            gaps.push_back({here, there, load, locked, elapsed, count});
            elapsed += Amount(distance(here, there)) * p.jump;
            here = there;
            if (elapsed > p.horizon) return false;
            if (job.kind == Kind::Waypoint) continue;
            if (code > 0) {
                if (elapsed > job.lastPickup || job.volume > p.capacity - load ||
                    count >= p.parcels)
                    return false;
                if (job.kind == Kind::Optional) {
                    if (p.rolling) {
                        if (job.collateral > p.budget - locked) return false;
                        locked += job.collateral;
                    } else {
                        if (job.collateral > available) return false;
                        available -= job.collateral;
                    }
                    candidate.reward += job.reward;
                    present[i] = true;
                }
                pickedAt[i] = elapsed;
                load += job.volume;
                ++count;
            } else {
                Amount age = p.acceptedAtPickup(job) ? elapsed - pickedAt[i] : elapsed;
                if (age + p.service > job.due) return false;
                load -= job.volume;
                if (p.rolling) locked -= job.collateral;
                --count;
            }
            elapsed += p.service;
        }
        gaps.push_back({here, p.finish, load, locked, elapsed, count});
        candidate.duration = elapsed + Amount(p.home(here)) * p.jump;
        return candidate.duration <= p.horizon;
    }

    // For equal detours, free the hold sooner. Random ties diversify repair.
    bool prefer(int cost, int span, int bestCost, int bestSpan) {
        if (cost != bestCost) return cost < bestCost;
        if (span != bestSpan) return span < bestSpan;
        return random() < 0.5;
    }

    bool insert(Candidate& current, int index) {
        const auto& job = p.jobs[index];
        Amount spare = p.horizon - current.duration - 2LL * p.service;
        if (spare < 0 || present[index] || (!p.rolling && job.collateral > available)) return false;
        int limit = int(spare / p.jump);
        // Any single detour has at most three legs, each bounded by the validated metric.
        constexpr int none = 4000000;
        int pickupCost = none, pickup = 0, bestCost = none, first = 0, last = 0;
        int a = job.pickup, b = job.delivery;
        for (int i = 0; i < int(gaps.size()); ++i) {
            const auto& [left, right, load, locked, elapsed, count] = gaps[i];
            if (job.volume > p.capacity - load || count >= p.parcels ||
                (p.rolling && job.collateral > p.budget - locked)) {
                // An earlier pickup cannot stay on board across this gap.
                pickupCost = none;
                continue;
            }
            int direct = distance(left, right);
            if (pickupCost != none) {
                int cost = pickupCost + distance(left, b) + distance(b, right) - direct;
                if (prefer(cost, i - pickup, bestCost, last - first)) {
                    first = pickup;
                    last = i;
                    bestCost = cost;
                }
            }
            int approach = distance(left, a);
            if (elapsed + Amount(approach) * p.jump > job.lastPickup) continue;
            int both = approach + distance(a, b) + distance(b, right) - direct;
            if (prefer(both, 0, bestCost, last - first)) {
                first = last = i;
                bestCost = both;
            }
            int detour = approach + distance(a, right) - direct;
            if (detour <= pickupCost) {
                pickup = i;
                pickupCost = detour;
            }
        }
        if (bestCost == none || bestCost > limit) return false;
        auto& route = current.route;
        route.insert(route.begin() + last, -1 - index);
        route.insert(route.begin() + first, 1 + index);
        if (schedule(current)) return true;
        // An insertion can delay another delivery past its deadline.
        route.erase(route.begin() + first);
        route.erase(route.begin() + last);
        schedule(current);
        return false;
    }

    Candidate fill(Route route, const std::vector<int>& order) {
        Candidate candidate{std::move(route)};
        if (!schedule(candidate)) return {};
        for (int index : order) {
            insert(candidate, index);
            if (Clock::now() >= end) break;
        }
        if (candidate.beats(best)) best = candidate;
        return candidate;
    }

    Route remove(Route route) {
        std::vector<int> choices;
        for (int code : route)
            if (code > p.mandatory) choices.push_back(code);
        if (choices.empty()) return route;
        std::size_t size = 1 + rng() % std::min<size_t>(9, choices.size());
        if (rng() % 2 != 0) {
            // Reinsert neighboring pickups together to move a whole stop.
            auto first = rng() % (choices.size() - size + 1);
            choices.erase(choices.begin(), choices.begin() + std::ptrdiff_t(first));
        } else
            std::shuffle(choices.begin(), choices.end(), rng);
        choices.resize(size);
        std::fill(present.begin(), present.end(), false);
        for (int code : choices)
            present[code - 1] = true;
        std::erase_if(route, [&](int code) { return present[std::abs(code) - 1]; });
        return route;
    }

    std::optional<Route> result() const {
        if (best.reward < 0) return std::nullopt;
        return best.route;
    }

    std::vector<int> optional() const {
        std::vector<int> order(p.jobs.size() - p.mandatory);
        std::iota(order.begin(), order.end(), p.mandatory);
        return order;
    }

  public:
    Builder(const Problem& problem, unsigned seed, double seconds)
        : p(problem), end(deadline(seconds)), rng(seed), pickedAt(p.jobs.size()),
          present(p.jobs.size()) {}

    std::optional<Route> construct(const std::vector<int>& ranked) {
        auto order = optional();
        auto check = ranked;
        std::sort(check.begin(), check.end());
        if (check != order) throw std::invalid_argument("invalid ranking");
        fill(base(), ranked);
        if (Clock::now() < end) fill(base(), order);
        auto efficiency = [&](int i) {
            const Job& j = p.jobs[i];
            return double(j.reward) / std::max<Amount>(1, j.collateral);
        };
        std::stable_sort(order.begin(), order.end(),
                         [&](int i, int j) { return efficiency(i) > efficiency(j); });
        if (Clock::now() < end) fill(base(), order);
        return result();
    }

    std::optional<Route> repair(const Route& seed, const std::vector<int>& preferred,
                                Amount ceiling) {
        std::vector<bool> focus(p.jobs.size());
        for (int i : preferred) {
            if (i < p.mandatory || i >= int(p.jobs.size()))
                throw std::invalid_argument("invalid proposal");
            focus[i] = true;
        }
        auto order = optional();
        std::vector<double> priorities(p.jobs.size());
        Candidate current = fill(seed, {});
        // Stop after one unsuccessful restart per (job, system) pair.
        std::size_t lastGain = 0;
        constexpr int restartInterval = 128;
        for (std::size_t iteration = 0; best.reward < ceiling && Clock::now() < end; ++iteration) {
            if ((iteration - lastGain) / restartInterval >= p.jobs.size() * p.distance.size())
                break;
            bool restart = iteration % restartInterval == 0 || current.reward < 0;
            Route route = restart ? base() : remove(random() < 0.05 ? best.route : current.route);
            constexpr double weights[] = {0.2, 0.5, 0.95, 1.4};
            auto weight = weights[rng() % 4];
            for (int i : order)
                priorities[i] = p.jobs[i].reward * std::pow(0.15 + random(), weight);
            bool target = !preferred.empty() && iteration % 4 != 3;
            std::sort(order.begin(), order.end(), [&](int i, int j) {
                if (target && focus[i] != focus[j]) return bool(focus[i]);
                return priorities[i] > priorities[j];
            });
            if (target && restart)
                std::shuffle(
                    order.begin(),
                    std::find_if(order.begin(), order.end(), [&](int i) { return !focus[i]; }),
                    rng);
            Amount before = best.reward;
            auto trial = fill(std::move(route), order);
            if (best.reward > before) lastGain = iteration;
            if (restart || !current.beats(trial) || random() < 0.17) current = std::move(trial);
        }
        return result();
    }
};
} // namespace

std::optional<Route> Problem::construct(const std::vector<int>& ranked, double seconds) const {
    return Builder(*this, 0, seconds).construct(ranked);
}

std::optional<Route> Problem::repair(const Route& seed, const std::vector<int>& preferred,
                                     Amount ceiling, unsigned randomSeed, double seconds) const {
    // The seed crosses the Python boundary. Validate every index and pair before indexing.
    std::vector<int> stage(jobs.size());
    for (int i = 0; i < mandatory; ++i)
        if (jobs[i].kind == Kind::Aboard) stage[i] = 1;
    for (int code : seed) {
        if (!code || code < -int(jobs.size()) || code > int(jobs.size()))
            throw std::invalid_argument("invalid visit");
        int i = std::abs(code) - 1;
        if (stage[i] != (code > 0 ? 0 : 1)) throw std::invalid_argument("invalid visit order");
        stage[i] = (code < 0 || jobs[i].kind == Kind::Waypoint) ? 2 : 1;
    }
    for (int i = 0; i < int(stage.size()); ++i)
        if (stage[i] == 1 || (i < mandatory && stage[i] != 2))
            throw std::invalid_argument("incomplete seed");
    return Builder(*this, randomSeed, seconds).repair(seed, preferred, ceiling);
}
} // namespace courier
