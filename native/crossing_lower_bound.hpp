#pragma once

#include "indexed_route_problem.hpp"
#include <bit>
#include <bitset>
#include <span>

namespace courier {
// A split charges each gate leg that changes sides. The sum of the charges
// must never exceed the leg's distance. We use half jumps for integer arithmetic.
struct WeightedPartition {
    static constexpr int maxSystems = 10;
    std::bitset<maxSystems> systems;
    int weight;
    int sideOf(int system) const { return systems[system]; }
};

std::vector<WeightedPartition> partitionJumpDistances(const IndexedRouteProblem& problem);

// Minimum trips for each subset of parcels crossing one way. The exponential
// table is optional. For larger groups, count parcels requiring dedicated trips.
struct TripCounts {
    static constexpr int maxItems = 16;
    std::vector<unsigned> taskBits;
    std::vector<std::uint8_t> trips{0};

    // A direction with too many parcels for subset DP stores two counts:
    // all parcels in the low word and dedicated loads in the high word.
    static constexpr unsigned dedicated = 1u << 16;
    int minimumTrips(unsigned subset) const {
        if (!trips.empty()) {
            return trips[subset];
        }
        return std::max(int(subset != 0), int(subset / dedicated));
    }
    void precompute(const IndexedRouteProblem& problem, WeightedPartition split, int originSide,
                    Clock::time_point deadline);
};

class CrossingLowerBound {
    struct PartitionTrips {
        WeightedPartition split;
        TripCounts tripsByDirection[2];
        // Compressed masks for the two directions and endpoint membership.
        struct CrossingMask {
            unsigned outbound, inbound, destination;
        };
        std::vector<CrossingMask> taskMasks;
    };
    std::vector<PartitionTrips> partitions;
    int finishSystem;

  public:
    CrossingLowerBound(const IndexedRouteProblem& problem, Clock::time_point deadline);
    bool empty() const { return partitions.empty(); }

    // Visit each outstanding task. At the root all tasks start at their
    // pickup, except parcels already on the ship, which start at system 0.
    template <class Each>
    bool canFitJumpBudget(int currentSystem, int remainingJumps, Each forEachTask) const {
        Amount cost = 0;
        for (const auto& boundary : partitions) {
            unsigned outbound = 0, inbound = 0, destinations = 0;
            int currentSide = boundary.split.sideOf(currentSystem);
            forEachTask([&](int index, bool aboard) {
                const auto& item = boundary.taskMasks[index];
                // A carried item only needs to cross if its destination is
                // still opposite us. Ignoring any extra detours is optimistic.
                if (!aboard || currentSide == 0) {
                    outbound += item.outbound;
                }
                if (!aboard || currentSide == 1) {
                    inbound += item.inbound;
                }
                destinations |= item.destination;
            });
            int forward = boundary.tripsByDirection[0].minimumTrips(outbound);
            int reverse = boundary.tripsByDirection[1].minimumTrips(inbound);
            if (currentSide) {
                std::swap(forward, reverse);
            }
            if (destinations & (1u << (1 - currentSide))) {
                forward = std::max(1, forward);
            }

            // Crossings alternate. An open route may end on either side.
            int across = finishSystem >= 0 && boundary.split.sideOf(finishSystem) != currentSide;
            int crossings = finishSystem < 0 ? std::max(2 * forward - 1, 2 * reverse)
                                             : 2 * std::max(forward, reverse + across) - across;
            cost += Amount(crossings) * boundary.split.weight;
            if (cost > 2LL * remainingJumps) {
                return false;
            }
        }
        return true;
    }
};
} // namespace courier
