"""BootLens: QNX 8.0 boot dependency & race analyzer (zero dependencies)."""

__version__ = "0.1.0"

from .analyzer import Analysis, Finding, analyze  # noqa: E402
from .parser import BuildFile, Command, Entry, parse_build_file, parse_build_text  # noqa: E402

__all__ = [
    "__version__", "Analysis", "Finding", "analyze",
    "BuildFile", "Command", "Entry", "parse_build_file", "parse_build_text",
]
