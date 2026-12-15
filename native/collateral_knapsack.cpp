#include "indexed_route_problem.hpp"
#include <numeric>

namespace courier {
// A locked wallet gives a 0/1 knapsack relaxation. Its value is a ceiling.
// The selected jobs still need a real itinerary before they earn any ISK.
std::optional<CollateralBound> IndexedRouteProblem::computeCollateralBound(double seconds) const {
    if (rollingCollateral || mandatoryCount == int(tasks.size())) return std::nullopt;
    auto deadline = searchDeadline(seconds);
    Amount availableFunds = collateralBudget - reservedCollateral;
    Amount collateralUnit = 0, unusedFunds = availableFunds;
    for (int i = mandatoryCount; i < int(tasks.size()); ++i) {
        collateralUnit = std::gcd(collateralUnit, tasks[i].collateral);
        if (unusedFunds >= 0) unusedFunds -= tasks[i].collateral;
    }
    if (unusedFunds >= 0) return std::nullopt; // All jobs fit the wallet.
    // Normalize exact currency units. Decline large tables without rounding.
    constexpr int maxCells = 2'000'000;
    int count = int(tasks.size()) - mandatoryCount;
    if (availableFunds / collateralUnit >= maxCells / count) return std::nullopt;
    int walletUnits = int(availableFunds / collateralUnit);
    std::vector<Amount> bestReward(walletUnits + 1, committedReward);
    std::vector<bool> takeContract(std::size_t(count) * (walletUnits + 1));
    for (int i = 0; i < count; ++i) {
        if (Clock::now() >= deadline) return std::nullopt;
        const auto& job = tasks[mandatoryCount + i];
        Amount cost = job.collateral / collateralUnit;
        for (int balance = walletUnits; balance >= cost; --balance) {
            Amount included = bestReward[balance - cost] + job.reward;
            if (included > bestReward[balance]) {
                bestReward[balance] = included;
                takeContract[i * (walletUnits + 1) + balance] = true;
            }
        }
    }
    std::vector<int> selected;
    int balance = walletUnits;
    for (int i = count - 1; i >= 0; --i) {
        if (takeContract[i * (walletUnits + 1) + balance]) {
            selected.push_back(mandatoryCount + i);
            balance -= int(tasks[mandatoryCount + i].collateral / collateralUnit);
        }
    }
    return CollateralBound{bestReward[walletUnits], selected};
}
} // namespace courier
