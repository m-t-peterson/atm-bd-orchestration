"""The sc-compose CLI and the wheel the scripts run with are each at or above the manifest's floor.

It runs in CI too, which installs the latest release (the version the script runtime resolves); locally it checks the installed release.
"""
from __future__ import annotations

import subprocess

import install


def test_sc_compose_cli_and_script_runtime_wheel_meet_the_floor():
    cli = subprocess.run(["sc-compose", "--version"], capture_output=True, text=True, check=True).stdout.split()[-1]
    # The scripts run under `uv run --script` with SCRIPT_HEADER, so that runtime's wheel is the one that counts.
    wheel = install.script_runtime_sc_compose_version()
    assert install.sc_compose_supported(cli) and install.sc_compose_supported(wheel), (
        f"the package needs the sc-compose CLI and the script runtime's wheel each >= {install.sc_compose_range()}; "
        f"CLI {cli}, wheel {wheel}. Install {install.sc_compose_upgrade()}.")
