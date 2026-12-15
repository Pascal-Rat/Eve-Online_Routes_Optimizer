#include "problem.hpp"
#include <utility>

namespace courier {
Problem::Problem(Matrix matrix, const std::vector<Row>& rows, int finish, int horizon, int jump,
                 int service, int parcels, Amount capacity, Amount budget, bool rolling)
    : distance(std::move(matrix)), finish(finish), horizon(horizon), jump(jump), service(service),
      parcels(parcels), capacity(capacity), budget(budget), rolling(rolling) {
    // Limit dimensions and all intermediate sums before entering the unchecked inner loops.
    if (distance.empty() || distance.size() > 65535 || rows.size() > 65535 || finish < -1 ||
        finish >= int(distance.size()) || horizon < 0 || jump <= 0 || service < 0 || parcels < 0 ||
        capacity < 0 || budget < 0)
        throw std::invalid_argument("unsupported route dimensions");
    const int n = int(distance.size());
    for (const auto& row : distance)
        if (int(row.size()) != n) throw std::invalid_argument("incomplete jump matrix");
    for (int i = 0; i < n; ++i)
        for (int j = 0; j < n; ++j) {
            int value = distance[i][j];
            if (value != distance[j][i]) symmetric = false;
            if (value < 0 || value > 1000000 || (i == j && value))
                throw std::invalid_argument("invalid jump metric");
        }
    // Projecting a trip onto a subset of its jobs must never lengthen travel.
    for (const auto& row : distance)
        for (int k = 0; k < n; ++k)
            for (int j = 0; j < n; ++j)
                if (row[j] > row[k] + distance[k][j])
                    throw std::invalid_argument("jump matrix violates triangle inequality");

    Amount remaining = Amount{1} << 62;
    Amount previous = remaining;
    for (const auto& [a, b, v, c, r, expiry, due, type] : rows) {
        if (a < 0 || a >= n || b < 0 || b >= n || v < 0 || c < 0 || r < 0 || r > remaining ||
            type < 0 || type > 3 || expiry > horizon || due > horizon)
            throw std::invalid_argument("invalid courier job");
        remaining -= r;
        auto kind = Kind(type);
        if (kind == Kind::Optional) {
            if (r > previous) throw std::invalid_argument("unsorted optional jobs");
            previous = r;
            if (rolling && due < horizon) relativeWindows = true;
        } else {
            if (mandatory != int(jobs.size()) || c > budget - reserved)
                throw std::invalid_argument("invalid commitments");
            if (kind == Kind::Waypoint && (a != b || v || c || r))
                throw std::invalid_argument("invalid waypoint");
            if (kind == Kind::Aboard) {
                if (v > capacity - initialLoad || ++initialCount > parcels)
                    throw std::invalid_argument("invalid initial cargo");
                initialLoad += v;
            }
            reserved += c;
            committed += r;
            ++mandatory;
        }
        jobs.push_back({int(a), int(b), v, c, r, expiry, due, kind});
    }
}
} // namespace courier
