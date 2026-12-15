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
    int outwardLegs, returnLegs;
};

// Either half can serve a job on its own. Across the join we need a pickup
// in the outward prefix and a delivery in the return suffix.
bool canImprove(const Join& join, const HalfPath& outbound, const HalfPath& inbound,
                const Endpoints& jobs, Amount bestReward) {
    const auto& bound = join.bound;
    ReachableJobs prefix = outbound.forward;
    ReachableJobs suffix = inbound.backward;
    Mask possible = prefix.served | suffix.served | (prefix.seen & suffix.seen);
    Amount unavailableReward = bound.missing(jobs.all & ~possible);
    Amount gap = bound.ceiling - unavailableReward - (bestReward + 1) * scale;
    if (gap < 0) {
        return false;
    }

    // Check legs from the midpoint out. If a job cannot finish entirely on
    // either side of a leg, it must ride that leg or forfeit its net reward.
    // Charge just one leg at a time to avoid charging the same job twice.
    Amount legBudget = gap + bound.legAllowance;
    for (int offset = 0; offset < join.returnLegs; ++offset) {
        if (offset < join.outwardLegs) {
            int leg = join.outwardLegs - offset - 1;
            Mask mustRide = possible & ~(outbound.before[leg] | suffix.served);
            if (bound.aboard(mustRide) > legBudget) {
                return false;
            }
            int system = outbound.system[leg];
            suffix.visit(jobs.delivery[system], jobs.pickup[system]);
        }
        int leg = join.returnLegs - offset - 1;
        Mask mustRide = possible & ~(inbound.after[leg] | prefix.served);
        if (bound.aboard(mustRide) > legBudget) {
            return false;
        }
        int system = inbound.system[leg];
        prefix.visit(jobs.pickup[system], jobs.delivery[system]);
    }
    return true;
}

void markVisits(std::span<unsigned> visits, const Join& join, const HalfPath& outbound,
                const HalfPath& inbound) {
    std::fill(visits.begin(), visits.end(), 0u);
    for (int visit = 0; visit <= join.outwardLegs; ++visit) {
        visits[outbound.system[visit]] |= 1u << visit;
    }
    // Both halves start at the depot. Reverse the return path, counting
    // the shared midpoint only once.
    int lastVisit = join.outwardLegs + join.returnLegs;
    for (int offset = 0; offset < join.returnLegs; ++offset) {
        visits[inbound.system[offset]] |= 1u << (lastVisit - offset);
    }
}

void searchMatchingHalves(const Join& join, const IndexedRouteProblem& problem,
                          const Endpoints& jobs, BestRoute& best) {
    unsigned visitBits[maxSystems];
    auto visits = std::span(visitBits).first(problem.distance.size());
    for (const auto& outbound : join.outward) {
        for (const auto& inbound : join.returning) {
            best.countState();
            if (!canImprove(join, outbound, inbound, jobs, best.reward)) {
                continue;
            }
            markVisits(visits, join, outbound, inbound);
            assignContracts(problem, visits, join.outwardLegs + join.returnLegs,
                            join.bound.jobLimit, best);
        }
    }
}

} // namespace
} // namespace itinerary

ItineraryAttempt searchSystemItineraries(const IndexedRouteProblem& problem, Amount rewardFloor,
                                         Clock::time_point deadline, int workers) {
    using namespace itinerary;
    auto eligibility = itineraryBudget(problem, rewardFloor);
    if (auto* skip = std::get_if<Skip>(&eligibility)) {
        return *skip;
    }
    auto [legs, jumps] = std::get<ItineraryBudget>(eligibility);
    try {
        Endpoints jobs(problem);
        auto cuts = partitionJumpDistances(problem);
        if (cuts.size() > maxCuts) {
            cuts.resize(maxCuts);
        }
        Groups groups;
        if (!enumerateHalves(groups, problem, jobs, cuts, legs, jumps, deadline)) {
            return Skip{"path index budget"};
        }
        std::map<TripProfile, std::unique_ptr<TripBound>> bounds;
        std::vector<Join> joins;
        std::size_t tableBytes = 0;
        // Split every walk at its middle visit, giving the extra leg of
        // an odd walk to the return half. No padding or assumed tour length.
        for (const auto& [outwardKey, outward] : groups) {
            if (Clock::now() >= deadline) {
                throw SearchTimeout{};
            }
            if (!outwardKey.legs) {
                continue;
            }
            for (const auto& [returnKey, returning] : groups) {
                if (outwardKey.system != returnKey.system || returnKey.legs < outwardKey.legs ||
                    returnKey.legs > outwardKey.legs + 1 ||
                    outwardKey.jumps + returnKey.jumps > jumps) {
                    continue;
                }
                TripProfile profile{outwardKey.jumps + returnKey.jumps,
                                    add(outwardKey.crossings, returnKey.crossings)};
                auto [entry, inserted] = bounds.try_emplace(profile);
                if (inserted) {
                    if (Clock::now() >= deadline) {
                        throw SearchTimeout{};
                    }
                    entry->second = boundTrips(problem, cuts, profile, rewardFloor);
                    tableBytes += sizeof(TripProfile) + (entry->second ? sizeof(TripBound) : 0);
                }
                if (tableBytes + joins.size() * sizeof(Join) > indexBudget) {
                    return Skip{"join index budget"};
                }
                if (entry->second) {
                    joins.push_back(
                        {*entry->second, outward, returning, outwardKey.legs, returnKey.legs});
                }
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
