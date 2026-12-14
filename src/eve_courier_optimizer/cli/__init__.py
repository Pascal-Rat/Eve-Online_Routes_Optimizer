"""Command-line entry points."""

from .arguments import build_parser
from .commands import main

__all__ = ["build_parser", "main"]
