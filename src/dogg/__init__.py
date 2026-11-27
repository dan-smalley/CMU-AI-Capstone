"""dogg.foo."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("dogg")
except PackageNotFoundError:  # pragma: no cover - running from a source tree
    __version__ = "0.0.0"
