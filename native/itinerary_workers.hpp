#pragma once

#include "itinerary_assignment.hpp"
#include <future>
#include <mutex>
#include <thread>

namespace courier::itinerary {
// The caller owns the path index for the duration of this synchronous search.
template <typename SearchGroup>
RewardSearchResult searchGroups(std::size_t groupCount, Amount floor, Clock::time_point deadline,
                                int workers, const SearchGroup& searchGroup) {
    // Publish improvements between groups. Workers search independently
    // inside a group, so the inner loop never needs synchronization.
    std::mutex queue;
    std::size_t next = 0;
    BestRoute best{floor, std::nullopt, 0, deadline};
    bool complete = true;
    auto run = [&] {
        std::unique_lock lock(queue);
        while (complete && next < groupCount) {
            const auto index = next++;
            BestRoute local{best.reward, std::nullopt, 0, deadline};
            lock.unlock();
            bool finished = true;
            try {
                if (Clock::now() >= deadline) {
                    throw SearchTimeout{};
                }
                searchGroup(index, local);
            } catch (const SearchTimeout&) {
                finished = false;
            }
            lock.lock();
            complete &= finished;
            best.states += local.states;
            if (local.reward > best.reward) {
                best.reward = local.reward;
                best.visits = std::move(local.visits);
            }
        }
    };
    std::vector<std::future<void>> pending;
    int count = std::min({workers, int(groupCount), int(std::thread::hardware_concurrency())});
    for (int i = 1; i < count; ++i) {
        pending.push_back(std::async(std::launch::async, run));
    }
    run();
    for (auto& task : pending) {
        task.get();
    }
    return {complete, best.reward, std::move(best.visits), best.states};
}
} // namespace courier::itinerary
