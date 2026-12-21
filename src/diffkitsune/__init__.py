"""DiffKitsune local snapshot debugger."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from diffkitsune.sdk import Trace

__all__ = ["Trace"]
__version__ = "1.0.0"


def __getattr__(name: str) -> Any:
    # Trace is imported on first use, so loading the pytest plugin stays cheap.
    if name == "Trace":
        from diffkitsune.sdk import Trace

        return Trace
    raise AttributeError(f"module 'diffkitsune' has no attribute {name!r}")
