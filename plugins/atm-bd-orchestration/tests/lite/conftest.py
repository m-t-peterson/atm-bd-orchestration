"""Expose the lite hook fixture to pytest."""
import sys
from pathlib import Path

from lite_helpers import hooks  # noqa: F401

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from host_isolation import _fixed_atm_identity  # noqa: E402,F401
