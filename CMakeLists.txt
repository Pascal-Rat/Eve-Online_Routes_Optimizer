cmake_minimum_required(VERSION 3.24...4.0)
project(courier LANGUAGES CXX)
if(APPLE)
    message(FATAL_ERROR "EVE Courier supports Linux and Windows only.")
endif()

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_SCAN_FOR_MODULES OFF)
find_package(Python REQUIRED COMPONENTS Interpreter Development.Module)
find_package(pybind11 CONFIG REQUIRED)

pybind11_add_module(_native NO_EXTRAS
    native/route_bindings.cpp
    native/indexed_route_problem.cpp
    native/search_policy.cpp
    native/route_builder.cpp
    native/single_lane_packing.cpp
    native/collateral_knapsack.cpp
    native/contract_selection.cpp
    native/system_itineraries.cpp
    native/itinerary_paths.cpp
    native/itinerary_assignment.cpp
    native/itinerary_bounds.cpp
    native/stop_order_search.cpp
    native/crossing_lower_bound.cpp)

# Only import the heavier CP-SAT module when a route needs a system-tour bound.
include(cmake/OrTools.cmake)
# Record the SDK version without loading the CP-SAT runtime for benchmark metadata.
target_compile_definitions(_native PRIVATE COURIER_ORTOOLS_VERSION="${ortools_VERSION}")
pybind11_add_module(_bounds NO_EXTRAS
    native/bounds/bound_bindings.cpp
    native/bounds/trip_flow_bound.cpp
    native/bounds/contract_conflicts.cpp
    native/bounds/trip_flow_constraints.cpp)
target_link_libraries(_bounds PRIVATE ortools::ortools)
# Match the prebuilt SDK: Abseil adds iterator-generation fields under ASan.
target_compile_definitions(_bounds PRIVATE NDEBUG_SANITIZER)
if(UNIX)
    set_target_properties(_bounds PROPERTIES INSTALL_RPATH "$ORIGIN")
endif()
install(TARGETS _native _bounds DESTINATION eve_courier_optimizer)
