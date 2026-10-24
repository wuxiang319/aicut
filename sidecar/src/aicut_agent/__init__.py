"""AICut sidecar: drive the AICut/Shotcut editor from scripts and AI agents."""

__version__ = "0.2.0"

from .client import ShotcutClient, ShotcutError, load_connection_info  # noqa: E402

__all__ = ["ShotcutClient", "ShotcutError", "load_connection_info", "__version__"]
