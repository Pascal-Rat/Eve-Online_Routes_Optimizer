"""Build the optional closed-loop solver alongside the portable Python planner."""

from pybind11.setup_helpers import Pybind11Extension
from setuptools import setup

setup(
    ext_modules=[
        Pybind11Extension(
            "eve_courier_optimizer.optimization.search._loop",
            ["src/eve_courier_optimizer/optimization/search/loop.cpp"],
            cxx_std=20,
            optional=True,
        )
    ]
)
