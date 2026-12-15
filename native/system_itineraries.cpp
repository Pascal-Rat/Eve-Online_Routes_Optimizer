#include "system_itineraries.hpp"
#include "itinerary_paths.hpp"
#include "itinerary_workers.hpp"

namespace courier {
namespace itinerary {
namespace {
struct Join {
    const TripBound& bound;
    const std::vector<HalfPath>& outward;
    const std::vector<HalfPath>& returning;
    int left, right;
};

void searchMatchingHalves(const Join& join, const IndexedRouteProblem& problem,
                          const Endpoints& jobs, BestRoute& best) {
    const auto& [bound, outward, returning, left, right] = join;
    for (const auto& a : outward)
        for (const auto& b : returning) {
            best.countState();
            ReachableJobs prefix = a.forward, suffix = b.backward;
            Mask possible = prefix.served | suffix.served | (prefix.seen & suffix.seen);
            Amount gap =
                bound.ceiling - (best.reward + 1) * scale - bound.missing(jobs.all ^ possible);
            if (gap < 0) continue;
            // A job that cannot finish on either side of a leg must ride it.
            bool fits = true;
            for (int i = 0; i < right; ++i) {
                if (i < left) {
                    int k = left - i - 1, u = a.system[k];
                    Mask required = possible & ~(a.before[k] | suffix.served);
                    if (bound.aboard(required) > gap + bound.legAllowance) {
                        fits = false;
                        break;
                    }
                    suffix.visit(jobs.delivery[u], jobs.pickup[u]);
                }
                int k = right - i - 1, v = b.system[k];
                Mask required = possible & ~(b.after[k] | prefix.served);
                if (bound.aboard(required) > gap + bound.legAllowance) {
                    fits = false;
                    break;
                }
                prefix.visit(jobs.pickup[v], jobs.delivery[v]);
            }
            if (!fits) continue;
            unsigned visits[maxSystems];
            std::fill_n(visits, problem.distance.size(), 0u);
            for (int i = 0; i <= left; ++i)
                visits[a.system[i]] |= 1u << i;
            for (int i = 0; i < right; ++i)
                visits[b.system[i]] |= 1u << (left + right - i);
            assignContracts(problem, visits, left + right, bound.jobLimit, best);
        }
}

} // namespace
} // namespace itinerary

ItineraryAttempt searchSystemItineraries(const IndexedRouteProblem& problem, Amount rewardFloor,
                                         Clock::time_point deadline, int workers) {
    using namespace itinerary;
    auto eligibility = itineraryBudget(problem, rewardFloor);
    if (auto* skip = std::get_if<Skip>(&eligibility)) return *skip;
    auto [legs, jumps] = std::get<ItineraryBudget>(eligibility);
    try {
        Endpoints jobs(problem);
        auto cuts = partitionJumpDistances(problem);
        if (cuts.size() > maxCuts) cuts.resize(maxCuts);
        Groups groups;
        if (!enumerateHalves(groups, problem, jobs, cuts, legs, jumps, deadline))
            return Skip{"path index budget"};
        std::map<TripProfile, std::unique_ptr<TripBound>> bounds;
        std::vector<Join> joins;
        std::size_t tableBytes = 0;
        // Split every walk at its middle visit, giving the extra leg of
        // an odd walk to the return half. No padding or assumed tour length.
        for (const auto& [a, outward] : groups) {
            if (Clock::now() >= deadline) throw SearchTimeout{};
            if (!a.legs) continue;
            for (const auto& [b, returning] : groups) {
                if (a.system != b.system || b.legs < a.legs || b.legs > a.legs + 1 ||
                    a.jumps + b.jumps > jumps)
                    continue;
                TripProfile key{a.jumps + b.jumps, add(a.crossings, b.crossings)};
                auto [it, inserted] = bounds.try_emplace(key);
                if (inserted) {
                    if (Clock::now() >= deadline) throw SearchTimeout{};
                    it->second = boundTrips(problem, cuts, key, rewardFloor);
                    tableBytes += sizeof(TripProfile) + (it->second ? sizeof(TripBound) : 0);
                }
                if (tableBytes + joins.size() * sizeof(Join) > indexBudget)
                    return Skip{"join index budget"};
                if (it->second) joins.push_back({*it->second, outward, returning, a.legs, b.legs});
            }
        }
        return searchGroups(joins.size(), rewardFloor, deadline, workers,
                            [&](std::size_t index, BestRoute& local) {
                                searchMatchingHalves(joins[index], problem, jobs, local);
                            });
    } catch (const SearchTimeout&) {
        return RewardSearchResult{false, rewardFloor, std::nullopt, 0};
    }
}
} // namespace courier
