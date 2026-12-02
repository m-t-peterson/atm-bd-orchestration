"""Set package test import paths and run skill suites against an installed copy."""
import sys
import tomllib
from pathlib import Path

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
def _fixed_atm_identity() -> Iterator[None]:
    """Tests run as a fixed ATM identity, never the host's; a test needing other values overrides them."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("ATM_TEAM", "test-team")
        patch.setenv("ATM_IDENTITY", "test-dev")
        yield
