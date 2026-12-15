cmake_minimum_required(VERSION 3.24...4.0)
project(courier LANGUAGES CXX)
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_SCAN_FOR_MODULES OFF)
find_package(Python REQUIRED COMPONENTS Interpreter Development.Module)
find_package(pybind11 CONFIG REQUIRED)

pybind11_add_module(_native NO_EXTRAS
    native/bindings.cpp native/problem.cpp native/batches.cpp
    native/collateral.cpp native/insertion.cpp native/search.cpp native/order.cpp native/crossings.cpp)

# Only import the heavier CP-SAT module when a route needs a system-tour bound.
include(cmake/OrTools.cmake)
# Record the SDK version without loading the CP-SAT runtime for benchmark metadata.
target_compile_definitions(_native PRIVATE COURIER_ORTOOLS_VERSION="${ortools_VERSION}")
pybind11_add_module(_bounds NO_EXTRAS native/bounds/bindings.cpp native/bounds/tour.cpp
    native/bounds/conflicts.cpp native/bounds/flow.cpp)
target_link_libraries(_bounds PRIVATE ortools::ortools)
# Match the prebuilt SDK: Abseil adds iterator-generation fields under ASan.
target_compile_definitions(_bounds PRIVATE NDEBUG_SANITIZER)
if(APPLE)
    set_target_properties(_bounds PROPERTIES INSTALL_RPATH "@loader_path")
elseif(UNIX)
    set_target_properties(_bounds PROPERTIES INSTALL_RPATH "$ORIGIN")
endif()
install(TARGETS _native _bounds DESTINATION eve_courier_optimizer)
