"""Run this pytest root with the shared host isolation fixture."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "plugins/atm-bd-orchestration/tests"))
from host_isolation import _fixed_atm_identity  # noqa: E402,F401  # pyright: ignore[reportMissingImports]
