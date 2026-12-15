#pragma once

#include "problem.hpp"
#include <bit>
#include <bitset>
#include <span>

namespace courier {
// A split charges each gate leg that changes sides. The sum of the charges
// must never exceed the leg's distance. We use half jumps for integer arithmetic.
struct Split {
    static constexpr int maxSystems = 10;
    std::bitset<maxSystems> systems;
    int weight;
    int side(int system) const { return systems[system]; }
};

std::vector<Split> splitDistances(const Problem& p);

// Minimum trips for each subset of parcels crossing one way. The exponential
// table is optional. For larger groups, count parcels requiring dedicated trips.
struct Packing {
    static constexpr int maxItems = 16;
    std::vector<unsigned> bit;
    std::vector<std::uint8_t> trips{0};

    int required(unsigned subset) const { return trips.empty() ? int(subset) : trips[subset]; }
    void build(const Problem& p, Split split, int side, Clock::time_point end);
};

class Crossings {
    struct Boundary {
        Split split;
        Packing loads[2];
        // Compressed masks for the two directions and endpoint membership.
        struct Parcel {
            unsigned out, back, destination;
        };
        std::vector<Parcel> parcels;
    };
    std::vector<Boundary> boundaries;
    int finish;

  public:
    Crossings(const Problem& p, Clock::time_point end);
    bool empty() const { return boundaries.empty(); }

    // Visit each outstanding task. At the root all tasks start at their
    // pickup, except parcels already on the ship, which start at system 0.
    template <class Each> bool fits(int here, int remaining, Each each) const {
        Amount cost = 0;
        for (const auto& boundary : boundaries) {
            unsigned out = 0, back = 0, destinations = 0;
            int side = boundary.split.side(here);
            each([&](int index, bool aboard) {
                const auto& item = boundary.parcels[index];
                // A carried item only needs to cross if its destination is
                // still opposite us. Ignoring any extra detours is optimistic.
                if (!aboard || side == 0) out += item.out;
                if (!aboard || side == 1) back += item.back;
                destinations |= item.destination;
            });
            int forward = boundary.loads[0].required(out);
            int reverse = boundary.loads[1].required(back);
            if (side) std::swap(forward, reverse);
            if (destinations & (1u << (1 - side))) forward = std::max(1, forward);

            // Crossings alternate. An open route may end on either side.
            int across = finish >= 0 && boundary.split.side(finish) != side;
            int steps = finish < 0 ? std::max(2 * forward - 1, 2 * reverse)
                                   : 2 * std::max(forward, reverse + across) - across;
            cost += Amount(steps) * boundary.split.weight;
            if (cost > 2LL * remaining) return false;
        }
        return true;
    }
};
} // namespace courier
