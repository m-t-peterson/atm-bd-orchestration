from __future__ import annotations

import asyncio
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
from contract_fixtures import RUNNING
from textual.worker import WorkerCancelled

from atm_bd_console import app as console
from atm_bd_console.result import Ok
from atm_bd_console.types import Config, Snapshot, State, StepResult

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "plugins/atm-bd-orchestration/tests"))
from host_isolation import _fixed_atm_identity  # noqa: F401  # pyright: ignore[reportMissingImports]


@pytest.fixture
def phase_repo(tmp_path: Path) -> Path:
    root = tmp_path / "phase-repo"
    shutil.copytree(Path(__file__).parent / "fixtures/beads/repo", root)
    (root / ".atm.toml").write_text('[atm]\ndefault_team = "atm-dev"\n')
    # The repository `git init` + `git remote add origin` would leave, written directly: no child process to wait on.
    git = root / ".git"
    for sub in ("objects/info", "objects/pack", "refs/heads", "refs/tags"):
        (git / sub).mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/main\n")
    (git / "config").write_text(
        "[core]\n\trepositoryformatversion = 0\n\tfilemode = true\n\tbare = false\n"
        '[remote "origin"]\n\turl = https://github.com/example/repo.git\n\tfetch = +refs/heads/*:refs/remotes/origin/*\n')
    return root

# Only the system directories a fake script or a source's own subprocess needs; never the caller's PATH.
SYSTEM_PATH = ("/usr/bin", "/bin")
_UNIT = "\x1f"  # separates argv items in the log
_RECORD = "\x1e"  # ends one invocation
HANG_GUARD_S = 60


class FakeStep:
    def __init__(self, snapshot: Snapshot = RUNNING, run_data=None) -> None:
        self.snapshot = snapshot
        self.calls: list[bool] = []
        self.run_data = run_data

    def __call__(self, config: Config, state: State, force_github: bool) -> StepResult:
        self.calls.append(force_github)
        if self.run_data is None:
            return StepResult(self.snapshot, state)
        sanity, quality_runs, findings = self.run_data
        return StepResult(self.snapshot, state, sanity=Ok(sanity), quality=Ok((quality_runs, findings)))


@pytest.fixture(autouse=True)
def no_mmdflux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(console.status, "status_text", lambda snapshot: (snapshot.mermaid, None))


async def settle(pilot) -> None:
    try:
        await asyncio.wait_for(pilot.app.workers.wait_for_complete(), timeout=HANG_GUARD_S)
    except WorkerCancelled:
        pass
    except TimeoutError as error:
        raise AssertionError(f"Textual workers did not complete within {HANG_GUARD_S} seconds") from error
    await pilot.pause()


async def _bounded(coro):
    try:
        return await asyncio.wait_for(coro, timeout=HANG_GUARD_S)
    except TimeoutError as error:
        raise AssertionError(f"Textual test scenario did not complete within {HANG_GUARD_S} seconds") from error


def run_scenario(coro):
    return asyncio.run(_bounded(coro))


@dataclass(frozen=True)
class FakeBin:
    """Fake executables on a controlled PATH; each invocation's argv is appended to `log`."""

    dir: Path
    log: Path

    def make(self, name: str, script: str) -> Path:
        executable = self.dir / name
        executable.write_text(
            "#!/bin/sh\n"
            f"printf '%s{_UNIT}' \"$(basename \"$0\")\" \"$@\" >> \"$FAKE_ARGV_LOG\"\n"
            f"printf '{_RECORD}' >> \"$FAKE_ARGV_LOG\"\n" + script
        )
        executable.chmod(0o755)
        return executable

    def argv(self) -> list[tuple[str, ...]]:
        """One tuple per invocation, in call order: (program name, *arguments)."""
        if not self.log.exists():
            return []
        records = self.log.read_text().split(_RECORD)[:-1]
        return [tuple(record.split(_UNIT)[:-1]) for record in records]


@pytest.fixture
def fake_bin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeBin:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "argv.log"
    monkeypatch.setenv("FAKE_ARGV_LOG", str(log))
    monkeypatch.setenv("PATH", ":".join((str(bin_dir), *SYSTEM_PATH)))
    return FakeBin(bin_dir, log)
