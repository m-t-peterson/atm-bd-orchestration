"""Run the lite QA template's rendered pour block against a recording fake `bd`."""
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

TEMPLATE = Path(__file__).resolve().parents[2] / "skills/atm-bd-lite/templates/qa.xml.j2"
FAKE_BD = """#!/bin/sh
printf '%s\\037' "$@" >> "$BD_LOG"; printf '\\n' >> "$BD_LOG"
if [ "$1" = show ]; then
  if [ -f "$BD_ROWS/$2.json" ]; then cat "$BD_ROWS/$2.json"; exit 0; fi
  exit 1
fi
exit 0
"""
ROWS = {
    "qa-1": {"id": "qa-1", "metadata": {"sprint_bead": "s-1", "phase_bead": "atm-phase-bo", "checked_bead": "dev-1"}},
    "dev-1": {"id": "dev-1", "metadata": {"branch": "work", "stack_bead": "stack-1"}},
}
FINDINGS = [{"id": "F-1", "title": "Blocking", "description": "it breaks", "blocking": True},
            {"id": "F-2", "title": "Minor", "description": "it itches", "blocking": False}]


def pour_block(tmp_path: Path) -> str:
    variables = {"task_id": "qa-1", "phase": "bo", "profile": "lite", "repo": "owner/repo", "pr_number": 42,
                 "branch": "work", "commit": "a" * 40}
    var_file = tmp_path / "vars.json"
    var_file.write_text(json.dumps(variables))
    rendered = subprocess.run(["sc-compose", "render", "--root", str(TEMPLATE.parent), "--strict", "--file",
                               str(TEMPLATE), "--var-file", str(var_file)],
                              capture_output=True, text=True, check=True, timeout=10).stdout
    match = re.search(r"^```bash\n(.*?)^```$", rendered, re.MULTILINE | re.DOTALL)
    assert match is not None, rendered
    return match.group(1)


def run_pour(tmp_path: Path, existing: tuple[str, ...] = ()) -> list[list[str]]:
    bin_dir, rows, scratch = tmp_path / "bin", tmp_path / "rows", tmp_path / "tmp"
    for path in (bin_dir, rows, scratch):
        path.mkdir(exist_ok=True)
    (bin_dir / "bd").write_text(FAKE_BD)
    (bin_dir / "bd").chmod(0o755)
    for bead_id, row in ROWS.items():
        (rows / f"{bead_id}.json").write_text(json.dumps([row]))
    for bead_id in existing:
        (rows / f"{bead_id}.json").write_text(json.dumps([{"id": bead_id, "metadata": {}}]))
    (scratch / "qa-1-findings.json").write_text(json.dumps(FINDINGS))
    log = tmp_path / "bd.log"
    log.write_text("")
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "BD_LOG": str(log),
           "BD_ROWS": str(rows), "TMPDIR": str(scratch)}
    subprocess.run(["bash", "-c", pour_block(tmp_path)], env=env, cwd=tmp_path, check=True, capture_output=True,
                   text=True, timeout=30)
    return [line.split("\x1f")[:-1] for line in log.read_text().splitlines()]


def option(call: list[str], name: str) -> str:
    return call[call.index(name) + 1]


def creates(calls: list[list[str]]) -> dict[str, list[str]]:
    return {option(call, "--id"): call for call in calls if call[0] == "create"}


def test_pour_gives_each_finding_dev_metadata_and_a_recheck_qa(tmp_path: Path) -> None:
    calls = run_pour(tmp_path)
    created = creates(calls)
    assert set(created) == {"F-1", "F-1-qa", "F-2", "F-2-qa"}
    assert option(created["F-1"], "--labels") == "phase-bo,stage:fix"
    assert json.loads(option(created["F-1"], "--metadata")) == {
        "sprint_bead": "s-1", "phase_bead": "atm-phase-bo", "stack_bead": "stack-1", "branch": "fix/F-1",
        "blocking": True}
    assert json.loads(option(created["F-2"], "--metadata"))["blocking"] is False
    assert option(created["F-1-qa"], "--labels") == "phase-bo,stage:qa"
    assert json.loads(option(created["F-1-qa"], "--metadata")) == {
        "sprint_bead": "s-1", "phase_bead": "atm-phase-bo", "checked_bead": "F-1"}
    assert "it breaks" in option(created["F-1-qa"], "--acceptance")
    edges = {(call[2], call[4]) for call in calls if call[:2] == ["dep", "add"]}
    assert edges == {("s-1", "F-1"), ("F-1-qa", "F-1"), ("s-1", "F-1-qa"),
                     ("atm-phase-bo", "F-2"), ("F-2-qa", "F-2"), ("atm-phase-bo", "F-2-qa")}


@pytest.mark.parametrize("existing", [("F-1",), ("F-1", "F-1-qa")])
def test_pour_rerun_skips_beads_that_exist_and_keeps_every_edge(tmp_path: Path, existing: tuple[str, ...]) -> None:
    calls = run_pour(tmp_path, existing)
    assert set(creates(calls)) == {"F-1", "F-1-qa", "F-2", "F-2-qa"} - set(existing)
    assert len([call for call in calls if call[:2] == ["dep", "add"]]) == 6
