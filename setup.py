"""Bundle the native planner in standard builds. Portable installs use OR-Tools alone."""

import os

from pybind11.setup_helpers import Pybind11Extension
from setuptools import setup

engine = Pybind11Extension(
    "eve_courier_optimizer._native",
    ["native/bindings.cpp", "native/problem.cpp", "native/search.cpp", "native/insertion.cpp"],
    depends=["native/problem.hpp"],
    cxx_std=20,
    extra_compile_args=["/O2"] if os.name == "nt" else ["-O3"],
)
setup(ext_modules=[] if os.getenv("EVE_COURIER_PORTABLE") == "1" else [engine])
