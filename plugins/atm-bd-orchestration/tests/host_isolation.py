"""The one autouse fixture every pytest root imports: a fixed ATM identity and no host bd config (HOME, BEADS_*)."""
import os
from collections.abc import Iterator
from pathlib import Path

import pytest


@pytest.fixture(autouse=True, scope="session")
def _fixed_atm_identity(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Tests run as a fixed ATM identity and without the host's bd config (HOME, BEADS_*); a test needing other values overrides them."""
    with pytest.MonkeyPatch.context() as patch:
        for name in [n for n in os.environ if n.startswith("BEADS_")]:
            patch.delenv(name)
        for name, sub in (("UV_CACHE_DIR", ".cache/uv"), ("UV_PYTHON_INSTALL_DIR", ".local/share/uv/python")):
            patch.setenv(name, os.environ.get(name, str(Path.home() / sub)))
        patch.setenv("HOME", str(tmp_path_factory.mktemp("home")))
        patch.setenv("ATM_TEAM", "test-team")
        patch.setenv("ATM_IDENTITY", "test-dev")
        yield
