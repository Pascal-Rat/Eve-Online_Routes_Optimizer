#include "order.hpp"
#include <numeric>

namespace courier {
namespace {
// A selection keeps only jobs that can still fit alongside its chosen prefix.
struct Selection {
    std::vector<int> pool;
    Amount reward, funds, available;
    int next = 0;
};

class Search {
    const Problem& p;
    Clock::time_point end;
    Crossings crossings;
    StopOrder order;
    int mandatoryServices = 0;
    std::vector<int> chosen;
    Amount best;
    std::optional<Route> route;
    std::uint64_t queries = 0;
    Exclusions rejected;

    void checkTime() const {
        if (Clock::now() >= end) throw Interrupted{};
    }

    bool fits(int count, int finalCount, int maxJumps = std::numeric_limits<int>::max()) {
        if (++queries % 512 == 0) checkTime();
        Amount actions = mandatoryServices + 2LL * (finalCount - p.mandatory);
        Amount available = p.horizon - actions * p.service;
        if (available < 0) return false;
        int limit = std::min(maxJumps, int(available / p.jump));
        auto jobs = std::span(chosen).first(count);
        // Until the selection could win, a necessary condition is enough.
        // On large maps direct order checks also help eliminate remote jobs.
        if (count < finalCount && !crossings.empty())
            return crossings.fits(0, limit, [&](auto add) {
                for (int i : jobs)
                    add(i, false);
            });
        return order.fits(jobs, limit);
    }

    // Jobs are sorted by reward. Reserve service time for the fewest additional
    // jobs that could beat the incumbent, counting the candidate only once.
    Selection filter(int count, std::span<const int> pool, Amount reward, Amount funds) {
        Selection result{{}, reward, funds, reward};
        std::vector<Amount> prefix{reward};
        for (int j : pool)
            prefix.push_back(prefix.back() + p.jobs[j].reward);
        auto needed = [&](Amount target) {
            return int(std::upper_bound(prefix.begin(), prefix.end(), target) - prefix.begin());
        };
        for (int i = 0; i < int(pool.size()); ++i) {
            if (result.available + (prefix.back() - prefix[i]) <= best) break;
            int j = pool[i];
            const auto& job = p.jobs[j];
            if (!p.rolling && job.collateral > funds) continue;
            int others = needed(best - job.reward);
            int extra = others <= i ? others + 1 : needed(best);
            chosen[count] = j;
            if (!fits(count + 1, count + extra)) {
                // A failed full manifest rules out every superset. A partial
                // test reserved time for future jobs, so its failure cannot.
                if (extra == 1 && rejected.size() < 256)
                    rejected.emplace_back(chosen.begin() + p.mandatory, chosen.begin() + count + 1);
                continue;
            }
            if (reward + job.reward > best) {
                best = reward + job.reward;
                route = order.route;
            }
            result.pool.push_back(j);
            result.available += job.reward;
        }
        return result;
    }

    void select() {
        std::vector<int> pool(p.jobs.size() - p.mandatory);
        std::iota(pool.begin(), pool.end(), p.mandatory);
        std::vector<Selection> stack;
        stack.push_back(filter(p.mandatory, pool, p.committed, p.budget - p.reserved));
        while (!stack.empty()) {
            auto& current = stack.back();
            if (current.available <= best || current.next == int(current.pool.size())) {
                stack.pop_back();
                continue;
            }
            int j = current.pool[current.next++];
            const auto& job = p.jobs[j];
            current.available -= job.reward;
            int count = p.mandatory + int(stack.size());
            chosen[count - 1] = j;
            stack.push_back(filter(count, std::span(current.pool).subspan(current.next),
                                   current.reward + job.reward,
                                   current.funds - (p.rolling ? 0 : job.collateral)));
        }
    }

  public:
    Search(const Problem& problem, Amount floor, double seconds)
        : p(problem), end(deadline(seconds)), crossings(p, end), order(p, end, crossings),
          chosen(p.jobs.size()), best(floor) {
        for (int i = 0; i < p.mandatory; ++i) {
            chosen[i] = i;
            auto kind = p.jobs[i].kind;
            if (kind != Kind::Waypoint) mandatoryServices += kind == Kind::Aboard ? 1 : 2;
        }
    }

    Refinement shorten(const std::vector<int>& selected, int jumps) {
        int count = p.mandatory;
        int previous = count - 1;
        for (int index : selected) {
            if (index <= previous || index >= int(p.jobs.size()))
                throw std::invalid_argument("invalid fixed job selection");
            chosen[count++] = index;
            previous = index;
        }
        try {
            while (jumps > 0) {
                checkTime();
                if (!fits(count, count, jumps - 1)) break;
                route = order.route;
                jumps = order.jumpsUsed;
            }
            return {true, route};
        } catch (const Interrupted&) {
            return {false, route};
        }
    }

    Exclusions takeExclusions() { return std::move(rejected); }
    Result run() {
        try {
            checkTime();
            if (best < 0) {
                if (!fits(p.mandatory, p.mandatory)) return {true, -1, std::nullopt, order.states};
                best = p.committed;
                route = order.route;
            }
            select();
            checkTime();
            return {true, best, route, order.states};
        } catch (const Interrupted&) {
            return {false, best, route, order.states};
        }
    }
};
} // namespace

Refinement Problem::shorten(const std::vector<int>& selected, int jumps, double seconds) const {
    return Search(*this, -1, seconds).shorten(selected, jumps);
}

std::pair<Result, Exclusions> Problem::exact(Amount floor, double seconds) const {
    if (floor < -1 || floor > (Amount{1} << 62))
        throw std::invalid_argument("invalid reward floor");
    Search search(*this, floor, seconds);
    auto result = search.run();
    if (std::get<0>(result)) return {std::move(result), Exclusions{}};
    return {std::move(result), search.takeExclusions()};
}
} // namespace courier
