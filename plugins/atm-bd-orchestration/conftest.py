"""Set package test import paths and run skill suites against an installed copy."""
import sys
import tomllib
from pathlib import Path

import os
from collections.abc import Iterator

import pytest

PKG = Path(__file__).resolve().parent
for path in (PKG, PKG / "tests", PKG / "skills/atm-bd-orchestration/scripts",
             PKG / "skills/atm-bd-orchestration/scripts/tests"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

def _profile_suites(package: Path) -> list[str]:
    names = {tomllib.loads(path.read_text(encoding="utf-8")).get("name")
             for path in (package / "skills").glob("*/profile.toml")}
    tests = package / "tests"
    return [f"tests/{path.name}" for path in sorted(tests.iterdir()) if path.is_dir() and path.name in names]


collect_ignore = ["skills", "agents", *_profile_suites(PKG)]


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
