"""Expose the lite hook fixture to pytest."""
from collections.abc import Iterator

import pytest
from lite_helpers import hooks  # noqa: F401


@pytest.fixture(autouse=True, scope="session")
def _fixed_atm_identity() -> Iterator[None]:
    """Tests run as a fixed ATM identity, never the host's; a test needing other values overrides them."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("ATM_TEAM", "test-team")
        patch.setenv("ATM_IDENTITY", "test-dev")
        yield
