"""Run the lite land template's rendered cascade block under bash against fake `gh`, `bd` and `atm`.

The fakes model a three-layer stack on `main`: branches, PRs, merge commits and check rollups. Merging a PR into its
base advances the base branch to the new merge commit, so the PR of the layer below sees its head move exactly as
GitHub reports it after a cascade step.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

LITE = Path(__file__).resolve().parents[2] / "skills" / "atm-bd-lite"
TEMPLATE = LITE / "templates" / "land.xml.j2"
H0, H1, H2 = "0" * 40, "1" * 40, "2" * 40
LAYERS = [{"branch": "work", "head": H0, "pr": 41, "base": "main"},
          {"branch": "fix/F-1", "head": H1, "pr": 42, "base": "work"},
          {"branch": "fix/F-2", "head": H2, "pr": 43, "base": "fix/F-1"}]
PASSING = [{"conclusion": "SUCCESS"}]

FAKE = r'''
import hashlib, json, os, sys
state_path, log_path = os.environ["FAKE_STATE"], os.environ["FAKE_LOG"]
state = json.load(open(state_path))
tool, args = sys.argv[1], sys.argv[2:]
stdin = sys.stdin.read() if tool == "atm" else ""
with open(log_path, "a") as log:
    log.write(json.dumps({"tool": tool, "args": args, "stdin": stdin}) + "\n")

def save():
    json.dump(state, open(state_path, "w"))

def opt(name):
    return args[args.index(name) + 1]

def pr_row(number):
    pr = state["prs"][str(number)]
    head = state["branches"][pr["branch"]]
    merge = pr.get("merge_commit")
    row = {"state": pr["state"], "headRefOid": head, "baseRefName": pr["base"],
           "mergeCommit": {"oid": merge} if merge else None,
           "statusCheckRollup": state["checks"].get(head, state["default_checks"]),
           "mergeable": pr.get("mergeable", "MERGEABLE")}
    return {key: row[key] for key in opt("--json").split(",")}

if tool == "bd":
    if args[0] == "list":
        print(json.dumps([{"id": "stack"}]))
    elif args[0] == "show":
        print(json.dumps([state["beads"][args[1]]]))
    elif args[0] == "update":
        key, value = opt("--set-metadata").split("=", 1)
        state["beads"][args[1]]["metadata"][key] = value
        save()
elif tool == "gh" and args[:2] == ["pr", "view"]:
    print(json.dumps(pr_row(args[2])))
elif tool == "gh" and args[:2] == ["pr", "merge"]:
    number = args[2]
    pr = state["prs"][number]
    head = state["branches"][pr["branch"]]
    if opt("--match-head-commit") != head or number in state.get("refuse", []):
        sys.exit(1)
    parents = state.get("parents", {}).get(number) or [state["branches"][pr["base"]], head]
    merge = hashlib.sha1(("merge" + number + "".join(parents)).encode()).hexdigest()
    state["commits"][merge] = parents
    state["branches"][pr["base"]] = merge
    pr["state"] = "MERGED"
    if number not in state.get("unconfirmed", []):
        pr["merge_commit"] = merge
    for branch, sha in state.get("push_after", {}).get(number, {}).items():
        state["branches"][branch] = sha
    save()
elif tool == "gh" and args[0] == "api":
    sha = args[1].rsplit("/", 1)[1]
    print(json.dumps({"sha": sha, "parents": [{"sha": p} for p in state["commits"].get(sha, [])]}))
elif tool == "atm":
    pass
else:
    sys.exit(f"unexpected {tool} {args}")
'''


def land_block(tmp_path: Path) -> str:
    variables = {"task_id": "land", "phase": "bo", "profile": "lite", "repo": "example/repo", "pr_number": 43,
                 "branch": "fix/F-2", "commit": H2}
    var_file = tmp_path / "vars.json"
    var_file.write_text(json.dumps(variables))
    rendered = subprocess.run(["sc-compose", "render", "--root", str(TEMPLATE.parent), "--strict", "--file",
                               str(TEMPLATE), "--var-file", str(var_file)],
                              capture_output=True, text=True, check=True, timeout=10).stdout
    [block] = re.findall(r"^```bash\n(.*?)^```$", rendered, re.MULTILINE | re.DOTALL)
    return block


class Stack:
    """A fake provider and bead store for one three-layer stack, and the land runs made against it."""

    def __init__(self, tmp_path: Path, **changes: object) -> None:
        self.dir = tmp_path
        self.state: dict[str, object] = {
            "branches": {"main": "m" * 40, **{layer["branch"]: layer["head"] for layer in LAYERS}},
            "prs": {str(layer["pr"]): {"branch": layer["branch"], "base": layer["base"], "state": "OPEN"}
                    for layer in LAYERS},
            "commits": {}, "checks": {}, "default_checks": PASSING,
            "beads": {"stack": {"id": "stack", "metadata": {"trunk": "main", "layers": LAYERS}},
                      "land": {"id": "land", "metadata": {}}},
            **changes,
        }
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir(parents=True)
        (tmp_path / "fake.py").write_text(FAKE)
        for tool in ("gh", "bd", "atm"):
            (bin_dir / tool).write_text(f'#!/bin/sh\nexec "{sys.executable}" "{tmp_path / "fake.py"}" {tool} "$@"\n')
            (bin_dir / tool).chmod(0o755)
        (tmp_path / ".atm-bd").mkdir()
        (tmp_path / ".atm-bd" / "phase-bo.toml").write_text(f'profile_path = "{LITE / "profile.toml"}"\n')
        self.state_path, self.log_path = tmp_path / "state.json", tmp_path / "log.jsonl"
        self.save()
        self.block = land_block(tmp_path)

    def save(self) -> None:
        self.state_path.write_text(json.dumps(self.state))

    def load(self) -> dict:
        return json.loads(self.state_path.read_text())

    def run(self) -> list[dict]:
        """Run the land block once; return this run's calls."""
        self.log_path.write_text("")
        env = {**os.environ, "PATH": f"{self.dir / 'bin'}{os.pathsep}{os.environ['PATH']}",
               "FAKE_STATE": str(self.state_path), "FAKE_LOG": str(self.log_path)}
        subprocess.run(["bash", "-c", self.block], env=env, cwd=self.dir, check=True, capture_output=True, text=True,
                       timeout=60)
        return [json.loads(line) for line in self.log_path.read_text().splitlines()]


def merges(calls: list[dict]) -> list[tuple[str, str]]:
    return [(call["args"][2], call["args"][call["args"].index("--match-head-commit") + 1])
            for call in calls if call["tool"] == "gh" and call["args"][:2] == ["pr", "merge"]]


def closes(calls: list[dict]) -> list[tuple[str, str]]:
    return [(call["args"][3], call["stdin"]) for call in calls if call["tool"] == "atm"]


def merge_commit(state: dict, pr: int) -> str:
    return state["prs"][str(pr)]["merge_commit"]


def test_three_layer_stack_cascades_each_pr_into_its_own_base_and_the_bottom_into_trunk(tmp_path: Path) -> None:
    stack = Stack(tmp_path)
    calls = stack.run()
    state = stack.load()
    m2, m1, m0 = merge_commit(state, 43), merge_commit(state, 42), merge_commit(state, 41)
    # each bound to the head land expected: the reviewed top head, then the merge commit the step above produced
    assert merges(calls) == [("43", H2), ("42", m2), ("41", m1)]
    assert state["commits"][m2] == [H1, H2] and state["commits"][m1] == [H0, m2]
    assert [state["prs"][str(n)]["base"] for n in (43, 42, 41)] == ["fix/F-1", "work", "main"]
    assert all(state["prs"][str(n)]["state"] == "MERGED" for n in (41, 42, 43))
    assert state["branches"]["main"] == m0
    [(outcome, report)] = closes(calls)
    assert outcome == "completed" and json.loads(report.split("```json\n")[1].split("```")[0]) == {"merged": m0}
    # reviewed heads are recorded on the land bead before the first merge
    first_merge = next(i for i, call in enumerate(calls) if call["args"][:2] == ["pr", "merge"])
    recorded = next(i for i, call in enumerate(calls) if call["tool"] == "bd" and call["args"][0] == "update")
    assert recorded < first_merge and calls[recorded]["args"][1] == "land"
    reviewed = json.loads(state["beads"]["land"]["metadata"]["reviewed_heads"])
    assert [(layer["pr"], layer["head"]) for layer in reviewed] == [(41, H0), (42, H1), (43, H2)]


def expect_halt(calls: list[dict], code: str, layer: str, merged: str) -> str:
    [(outcome, report)] = closes(calls)
    assert outcome == "refused"
    lines = report.splitlines()
    assert lines[0].startswith(f"{code}: ") and len(lines[0]) > len(code) + 2  # the failed invariant
    assert lines[1] == f"Stopped at {layer}."
    assert lines[2].startswith(f"Layers already merged: {merged}")
    assert lines[3].startswith("Next: fix the named cause, then re-run land")
    return report


def test_foreign_commit_on_a_lower_layer_halts_with_one_foreign_head_report(tmp_path: Path) -> None:
    foreign = "f" * 40
    stack = Stack(tmp_path, push_after={"43": {"fix/F-1": foreign}})
    calls = stack.run()
    assert merges(calls) == [("43", H2)]
    report = expect_halt(calls, "LAND.FOREIGN_HEAD", "layer 1 fix/F-1 (PR #42)", "layer 2 fix/F-2 (PR #43) into fix/F-1")
    assert foreign in report
    assert stack.load()["prs"]["41"]["state"] == "OPEN"


def test_expected_head_without_the_reviewed_head_as_parent_halts_not_descendant(tmp_path: Path) -> None:
    stack = Stack(tmp_path, parents={"43": ["9" * 40, H2]})
    calls = stack.run()
    assert merges(calls) == [("43", H2)]
    expect_halt(calls, "LAND.NOT_DESCENDANT", "layer 1 fix/F-1 (PR #42)", "layer 2 fix/F-2 (PR #43)")


@pytest.mark.parametrize("failure", ["check", "refused", "conflict"])
def test_middle_layer_failure_halts_once_and_rerun_completes_the_stack(tmp_path: Path, failure: str) -> None:
    stack = Stack(tmp_path)
    if failure == "check":
        # the middle layer's head after the top merge is the merge commit; key its checks to fail
        probe = Stack(tmp_path / "probe")
        probe.run()
        m2 = merge_commit(probe.load(), 43)
        stack.state["checks"] = {m2: [{"conclusion": "FAILURE"}]}
    elif failure == "refused":
        stack.state["refuse"] = ["42"]
    else:
        stack.state["refuse"] = ["42"]
        stack.state["prs"]["42"]["mergeable"] = "CONFLICTING"
    stack.save()
    first = stack.run()
    m2 = merge_commit(stack.load(), 43)
    code = {"check": "LAND.CHECK_FAILED", "refused": "LAND.REJECTED", "conflict": "LAND.CONFLICT"}[failure]
    assert merges(first) == [("43", H2)] + ([("42", m2)] if failure != "check" else [])
    expect_halt(first, code, "layer 1 fix/F-1 (PR #42)", f"layer 2 fix/F-2 (PR #43) into fix/F-1 at {m2}")
    assert stack.load()["prs"]["41"]["state"] == "OPEN"

    state = stack.load()  # the cause is fixed, then land is re-run
    state["checks"], state["refuse"] = {}, []
    stack.state_path.write_text(json.dumps(state))
    second = stack.run()
    final = stack.load()
    # the merged top layer is skipped; the middle layer's expected head is merged(PR(top))
    assert merges(second) == [("42", m2), ("41", merge_commit(final, 42))]
    assert not [call for call in second if call["tool"] == "bd" and call["args"][0] == "update"]
    [(outcome, _)] = closes(second)
    assert outcome == "completed" and final["branches"]["main"] == merge_commit(final, 41)


def test_merge_without_a_merge_commit_halts_unconfirmed(tmp_path: Path) -> None:
    stack = Stack(tmp_path, unconfirmed=["43"])
    calls = stack.run()
    assert merges(calls) == [("43", H2)]
    expect_halt(calls, "LAND.MERGE_UNCONFIRMED", "layer 2 fix/F-2 (PR #43)", "none")


def test_layer_with_no_reported_check_halts_and_merges_nothing(tmp_path: Path) -> None:
    stack = Stack(tmp_path, default_checks=[])
    calls = stack.run()
    assert merges(calls) == []
    expect_halt(calls, "LAND.NO_BLOCKING_CHECK", "layer 2 fix/F-2 (PR #43)", "none")


def test_no_setting_in_the_lite_skill_allows_an_ungated_merge() -> None:
    texts = [path for path in LITE.rglob("*") if path.suffix in {".md", ".j2", ".py", ".toml"}]
    assert texts and not [path for path in texts if "ungated" in path.read_text(encoding="utf-8").lower()]
