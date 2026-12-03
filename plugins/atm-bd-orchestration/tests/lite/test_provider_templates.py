"""The lite assignments render the selected provider's commands, and the land block runs them.

The land block runs under bash against one stateful fake of `gh` and `az` (and `bd`, `atm`, `sleep`) that models a
three-layer stack on `main`: branches, pull requests, merge commits and check states. Merging a pull request into its
base advances the base branch to the merge commit, so the layer below sees its head move as the provider reports it.
Each provider is reached only through its own commands from `providers.toml`; no network, no waits.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
from atm_bd_core.collect.provider import assignment_provider, resolve_provider

LITE = Path(__file__).resolve().parents[2] / "skills" / "atm-bd-lite"
TEMPLATES = LITE / "templates"
REPOS = {"gh": "owner/repo", "az": "contoso/Fabrikam/web"}
H0, H1, H2 = "0" * 40, "1" * 40, "2" * 40
LAYERS = [{"branch": "work", "head": H0, "pr": 41, "base": "main"},
          {"branch": "fix/F-1", "head": H1, "pr": 42, "base": "work"},
          {"branch": "fix/F-2", "head": H2, "pr": 43, "base": "fix/F-1"}]
PASSING = {"gh": ["SUCCESS"], "az": ["approved"]}

FAKE = r'''
import hashlib, json, os, re, sys
state_path, log_path = os.environ["FAKE_STATE"], os.environ["FAKE_LOG"]
state = json.load(open(state_path))
tool, args = os.path.basename(sys.argv[1]), sys.argv[2:]
stdin = sys.stdin.read() if tool == "atm" else ""
entry = {"tool": tool, "args": args, "stdin": stdin}

def save():
    json.dump(state, open(state_path, "w"))

def opt(name):
    return args[args.index(name) + 1]

def pr(number):
    return state["prs"][str(number)]

def head_of(number):
    return state["branches"][pr(number)["branch"]]

def checks_of(number):
    return state["checks"].get(head_of(number), state["default_checks"])

def merge(number, commit):
    p = pr(number)
    if commit != head_of(number) or number in state.get("refuse", []):
        return False
    if number in state.get("fail_completion", {}):  # accepted, then completion fails (Azure); the PR stays open
        p["merge_status"] = state["fail_completion"][number]
        return True
    parents = state.get("parents", {}).get(number) or [state["branches"][p["base"]], head_of(number)]
    sha = hashlib.sha1(("merge" + number + "".join(parents)).encode()).hexdigest()
    state["commits"][sha] = parents
    state["branches"][p["base"]] = sha
    p["state"] = "merged"
    if number not in state.get("unconfirmed", []):
        p["merge_commit"] = sha
    for branch, value in state.get("push_after", {}).get(number, {}).items():
        state["branches"][branch] = value
    return True

def readback(number):
    """The merge commit as a readback sees it; the first `late` readbacks of a completed PR still read empty."""
    p = pr(number)
    late = state.get("late", {}).get(number, 0)
    if late:
        state["late"][number] = late - 1
        save()
        return ""
    return p.get("merge_commit") or ""

def out(value):
    print(value if isinstance(value, str) else json.dumps(value))

code = 0
if tool == "bd":
    if args[0] == "list":
        out([{"id": "stack"}])
    elif args[0] == "show":
        out([state["beads"][args[1]]])
    elif args[0] == "update":
        key, value = opt("--set-metadata").split("=", 1)
        state["beads"][args[1]]["metadata"][key] = value
        save()
elif tool == "gh":
    if args[0] == "api":
        sha = args[1].rsplit("/", 1)[1]
        out(state["commits"].get(sha, []))
    elif args[:2] == ["pr", "merge"]:
        entry["bound"] = opt("--match-head-commit")
        entry["style"] = args[3]
        code = 0 if args[3] == "--merge" and merge(args[2], entry["bound"]) else 1
        save()
    else:
        p, fields = pr(args[2]), opt("--json")
        value = {"statusCheckRollup": checks_of(args[2]), "baseRefName": p["base"], "headRefOid": head_of(args[2]),
                 "state": p["state"], "mergeable": "conflicting" if p.get("conflicting") else "mergeable",
                 "state,mergeCommit": ""}[fields]
        if fields == "state,mergeCommit":  # read only here: the table above evaluates every entry
            value = readback(args[2])
        out(value)
elif tool == "az":
    if args[:2] == ["devops", "invoke"] and opt("--resource") == "commits":
        sha = [r for r in args if r.startswith("commitId=")][0].split("=", 1)[1]
        out(state["commits"].get(sha, []))
    elif args[0] == "rest":
        # the repository-scoped route: .../_apis/git/repositories/<repo>/pullrequests/<n>?api-version=7.1
        uri = opt("--uri")
        match = re.fullmatch(r"https://dev\.azure\.com/[^/]+/[^/]+/_apis/git/repositories/[^/]+/pullrequests/(\d+)"
                             r"\?api-version=7\.1", uri)
        if opt("--method") != "patch" or match is None or not opt("--body").startswith("@"):
            sys.exit(f"unexpected az rest {args}")
        number = match[1]
        body = json.load(open(opt("--body")[1:]))
        entry["number"], entry["body"] = number, body
        options = body.get("completionOptions", {})
        ok = (body.get("status") == "completed" and options.get("mergeStrategy") == "noFastForward"
              and options.get("bypassPolicy") is False)
        code = 0 if ok and merge(number, body["lastMergeSourceCommit"]["commitId"]) else 1
        save()
    elif args[:3] == ["repos", "pr", "policy"]:
        out(checks_of(opt("--id")))
    else:
        p, query = pr(opt("--id")), opt("--query")
        status = {"open": "active", "merged": "completed"}[p["state"]]
        value = {"lastMergeSourceCommit.commitId": head_of(opt("--id")), "targetRefName": "refs/heads/" + p["base"],
                 "status": status, "mergeStatus": p.get("merge_status", "succeeded")}.get(query)
        if value is None:  # the merged readback
            value = readback(opt("--id")) if status == "completed" else ""
        out(value)
elif tool in ("atm", "sleep"):
    pass
else:
    sys.exit(f"unexpected {tool} {args}")
with open(log_path, "a") as log:
    log.write(json.dumps(entry) + "\n")
sys.exit(code)
'''


def provider_vars(name: str) -> dict[str, str]:
    provider, issue = resolve_provider(None, name, REPOS[name])
    assert provider is not None and issue is None
    return assignment_provider(provider)


def render(tmp_path: Path, template: str, name: str, **extra: object) -> str:
    variables = {"task_id": "land", "phase": "bo", "profile": "lite", "repo": REPOS[name], "pr_number": 43,
                 "branch": "fix/F-2", "commit": H2, "provider": provider_vars(name), **extra}
    var_file = tmp_path / f"{template}.{name}.vars.json"
    var_file.write_text(json.dumps(variables))
    return subprocess.run(["sc-compose", "render", "--root", str(TEMPLATES), "--strict", "--file",
                           str(TEMPLATES / template), "--var-file", str(var_file)],
                          capture_output=True, text=True, check=True, timeout=10).stdout


def bash_blocks(text: str) -> list[str]:
    return re.findall(r"^```bash\n(.*?)^```$", text, re.MULTILINE | re.DOTALL)


class Stack:
    """A fake provider and bead store for one three-layer stack, and the land runs made against it."""

    def __init__(self, tmp_path: Path, name: str, **changes: object) -> None:
        self.dir, self.name = tmp_path, name
        self.state: dict[str, object] = {
            "branches": {"main": "m" * 40, **{layer["branch"]: layer["head"] for layer in LAYERS}},
            "prs": {str(layer["pr"]): {"branch": layer["branch"], "base": layer["base"], "state": "open"}
                    for layer in LAYERS},
            "commits": {}, "checks": {}, "default_checks": PASSING[name],
            "beads": {"stack": {"id": "stack", "metadata": {"trunk": "main", "layers": LAYERS}},
                      "land": {"id": "land", "metadata": {}}},
            **changes,
        }
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir(parents=True)
        (tmp_path / "fake.py").write_text(FAKE)
        for tool in ("gh", "az", "bd", "atm", "sleep"):
            (bin_dir / tool).write_text(f'#!/bin/sh\nexec "{sys.executable}" "{tmp_path / "fake.py"}" {tool} "$@"\n')
            (bin_dir / tool).chmod(0o755)
        foreign = {"gh": "az", "az": "gh"}[name]  # the other provider's CLI fails loudly
        (bin_dir / foreign).write_text(f'#!/bin/sh\necho "foreign provider command: {foreign} $*" >&2\nexit 97\n')
        (tmp_path / ".atm-bd").mkdir()
        (tmp_path / ".atm-bd" / "phase-bo.toml").write_text(f'profile_path = "{LITE / "profile.toml"}"\n')
        self.state_path, self.log_path = tmp_path / "state.json", tmp_path / "log.jsonl"
        self.save()
        [self.block] = bash_blocks(render(tmp_path, "land.xml.j2", name))

    def save(self) -> None:
        self.state_path.write_text(json.dumps(self.state))

    def load(self) -> dict:
        return json.loads(self.state_path.read_text())

    def run(self, waits: bool = False) -> list[dict]:
        """Run the land block once; return this run's calls. Land does not wait unless `waits` allows it."""
        self.log_path.write_text("")
        env = {**os.environ, "PATH": f"{self.dir / 'bin'}{os.pathsep}{os.environ['PATH']}",
               "FAKE_STATE": str(self.state_path), "FAKE_LOG": str(self.log_path), "TMPDIR": str(self.dir)}
        subprocess.run(["bash", "-c", self.block], env=env, cwd=self.dir, check=True, capture_output=True,
                       text=True, timeout=60)
        calls = [json.loads(line) for line in self.log_path.read_text().splitlines()]
        assert waits or not [call for call in calls if call["tool"] == "sleep"], "land waited"
        return calls


def merges(calls: list[dict]) -> list[tuple[str, str]]:
    """(pr, head the merge was bound to) for each merge request, gh or az."""
    found = []
    for call in calls:
        if call["tool"] == "gh" and call["args"][:2] == ["pr", "merge"]:
            found.append((call["args"][2], call["bound"]))
        elif call["tool"] == "az" and "body" in call:
            found.append((call["number"], call["body"]["lastMergeSourceCommit"]["commitId"]))
    return found


def closes(calls: list[dict]) -> list[tuple[str, str]]:
    return [(call["args"][3], call["stdin"]) for call in calls if call["tool"] == "atm"]


def merge_commit(state: dict, pr: int) -> str:
    return state["prs"][str(pr)]["merge_commit"]


def expect_halt(calls: list[dict], code: str, layer: str, merged: str) -> str:
    [(outcome, report)] = closes(calls)
    assert outcome == "refused"
    lines = report.splitlines()
    assert lines[0].startswith(f"{code}: ") and len(lines[0]) > len(code) + 2, report
    assert lines[1] == f"Stopped at {layer}.", report
    assert lines[2].startswith(f"Layers already merged: {merged}"), report
    assert lines[3].startswith("Next: fix the named cause, then re-run land"), report
    return report


@pytest.mark.parametrize("name", ["gh", "az"])
def test_three_layer_cascade_merges_each_pr_with_the_providers_command_bound_to_the_expected_head(tmp_path, name):
    stack = Stack(tmp_path, name)
    calls = stack.run()
    state = stack.load()
    m2, m1, m0 = merge_commit(state, 43), merge_commit(state, 42), merge_commit(state, 41)
    # the lower layers' heads advanced by the cascade merge commits; each merge is bound to that expected head
    assert merges(calls) == [("43", H2), ("42", m2), ("41", m1)]
    assert state["commits"][m2] == [H1, H2] and state["commits"][m1] == [H0, m2]
    assert [state["prs"][str(n)]["base"] for n in (43, 42, 41)] == ["fix/F-1", "work", "main"]
    assert all(state["prs"][str(n)]["state"] == "merged" for n in (41, 42, 43))
    assert state["branches"]["main"] == m0
    [(outcome, report)] = closes(calls)
    assert outcome == "completed" and json.loads(report.split("```json\n")[1].split("```")[0]) == {"merged": m0}
    # reviewed heads are recorded on the land bead before the first merge
    first_merge = next(i for i, call in enumerate(calls) if call["tool"] == name and ("bound" in call or "body" in call))
    recorded = next(i for i, call in enumerate(calls) if call["tool"] == "bd" and call["args"][0] == "update")
    assert recorded < first_merge and calls[recorded]["args"][1] == "land"
    reviewed = json.loads(state["beads"]["land"]["metadata"]["reviewed_heads"])
    assert [(layer["pr"], layer["head"]) for layer in reviewed] == [(41, H0), (42, H1), (43, H2)]
    if name == "gh":
        assert {call["style"] for call in calls if "style" in call} == {"--merge"}  # MERGE_STYLE
    else:  # every completion names its own strategy and no bypass, so nothing is inherited
        for call in calls:
            if "body" in call:
                assert call["body"]["completionOptions"] == {"mergeStrategy": "noFastForward", "bypassPolicy": False,
                                                             "deleteSourceBranch": False}
    assert not [call for call in calls if call["tool"] == {"gh": "az", "az": "gh"}[name]]


@pytest.mark.parametrize("name", ["gh", "az"])
def test_a_foreign_head_at_a_lower_layer_halts_with_one_report(tmp_path, name):
    stack = Stack(tmp_path, name, push_after={"43": {"fix/F-1": "f" * 40}})
    calls = stack.run()
    assert merges(calls) == [("43", H2)]
    expect_halt(calls, "LAND.FOREIGN_HEAD", "layer 1 fix/F-1 (PR #42)", "layer 2 fix/F-2 (PR #43) into fix/F-1")


@pytest.mark.parametrize("name", ["gh", "az"])
def test_an_expected_head_without_the_reviewed_head_as_parent_halts_not_descendant(tmp_path, name):
    stack = Stack(tmp_path, name, parents={"43": ["9" * 40, H2]})
    calls = stack.run()
    expect_halt(calls, "LAND.NOT_DESCENDANT", "layer 1 fix/F-1 (PR #42)", "layer 2 fix/F-2 (PR #43)")


@pytest.mark.parametrize("failure", ["check", "refused", "conflict"])
@pytest.mark.parametrize("name", ["gh", "az"])
def test_a_failed_middle_layer_halts_once_and_re_entry_skips_the_merged_top(tmp_path, name, failure):
    probe = Stack(tmp_path / "probe", name)
    probe.run()
    m2 = merge_commit(probe.load(), 43)
    changes: dict[str, object] = {}
    if failure == "check":  # the middle layer's head after the top merge is the merge commit; its checks fail
        changes["checks"] = {m2: {"gh": ["FAILURE"], "az": ["rejected"]}[name]}
    else:  # the provider refuses the merge; a conflict is told from a rejection by the merge state
        changes["refuse"] = ["42"]
    stack = Stack(tmp_path / "run", name, **changes)
    if failure == "conflict":
        stack.state["prs"]["42"].update({"gh": {"conflicting": True}, "az": {"merge_status": "conflicts"}}[name])
        stack.save()
    first = stack.run()
    code = {"check": "LAND.CHECK_FAILED", "refused": "LAND.REJECTED", "conflict": "LAND.CONFLICT"}[failure]
    assert merges(first) == [("43", H2)] + ([("42", m2)] if failure != "check" else [])
    expect_halt(first, code, "layer 1 fix/F-1 (PR #42)", f"layer 2 fix/F-2 (PR #43) into fix/F-1 at {m2}")
    assert stack.load()["prs"]["41"]["state"] == "open"
    state = stack.load()  # the cause is fixed, then land is re-run
    state["checks"], state["refuse"] = {}, []
    state["prs"]["42"].pop("conflicting", None)
    state["prs"]["42"].pop("merge_status", None)
    stack.state_path.write_text(json.dumps(state))
    second = stack.run()
    final = stack.load()
    # the merged top layer is skipped; the middle layer's expected head is merged(PR(top)); heads are not re-recorded
    assert merges(second) == [("42", m2), ("41", merge_commit(final, 42))]
    assert not [call for call in second if call["tool"] == "bd" and call["args"][0] == "update"]
    assert closes(second)[0][0] == "completed" and final["branches"]["main"] == merge_commit(final, 41)


@pytest.mark.parametrize(("status", "code"), [("conflicts", "LAND.CONFLICT"), ("rejectedByPolicy", "LAND.REJECTED")])
def test_a_failed_azure_completion_closes_land_refused_instead_of_looping(tmp_path, status, code):
    stack = Stack(tmp_path, "az", fail_completion={"43": status})
    calls = stack.run()
    assert merges(calls) == [("43", H2)]
    expect_halt(calls, code, "layer 2 fix/F-2 (PR #43)", "none")


def test_a_non_build_policy_waiting_on_reviewers_is_pending_not_failing():
    # the Azure checks query reports a non-build blocking policy's rejected as waiting; with only that, land waits
    variables = provider_vars("az")
    query = shlex.split(variables["checks"])[shlex.split(variables["checks"]).index("--query") + 1]
    assert "configuration.type.displayName == 'Build'" in query and "'waiting'" in query
    assert json.loads(shlex.split(variables["pending"])[0]) == ["queued", "running", "waiting"]
    assert "notapplicable" not in variables["passing"]


@pytest.mark.parametrize("name", ["gh", "az"])
def test_a_merge_without_a_merge_commit_and_a_pr_with_no_check_halt(tmp_path, name):
    stack = Stack(tmp_path / "unconfirmed", name, unconfirmed=["43"])
    expect_halt(stack.run(waits=True), "LAND.MERGE_UNCONFIRMED", "layer 2 fix/F-2 (PR #43)", "none")
    stack = Stack(tmp_path / "none", name, default_checks=[])
    calls = stack.run()
    assert merges(calls) == []
    expect_halt(calls, "LAND.NO_BLOCKING_CHECK", "layer 2 fix/F-2 (PR #43)", "none")


@pytest.mark.parametrize("name", ["gh", "az"])
def test_a_merge_commit_that_reads_back_late_is_polled_for_not_reported_unconfirmed(tmp_path, name):
    """The PR reads completed while the first merge-commit readbacks are still empty: land waits and proceeds."""
    stack = Stack(tmp_path, name, late={"43": 2})
    calls = stack.run(waits=True)
    assert [call for call in calls if call["tool"] == "sleep"], "land never re-polled"
    [(outcome, report)] = closes(calls)
    assert outcome == "completed", report
    assert all(stack.load()["prs"][str(n)]["state"] == "merged" for n in (41, 42, 43))


def test_qa_names_only_the_providers_commands(tmp_path):
    gh = render(tmp_path, "qa.xml.j2", "gh", task_id="qa-1")
    az = render(tmp_path, "qa.xml.j2", "az", task_id="qa-1")
    assert "sc-gh-stack-view" in gh and "sc-gh-stack-view" not in az
    assert "az repos pr show --id 43" in az and "--org https://dev.azure.com/contoso" in az
    assert "gh " not in bash_blocks(az)[0]
    assert "gh pr view 43" in gh and "az " not in gh


@pytest.mark.parametrize(("name", "clone"), [("gh", "https://github.com/owner/repo.git"),
                                             ("az", "https://dev.azure.com/contoso/Fabrikam/_git/web")])
def test_dev_clones_the_providers_clone_url_and_az_create_names_the_organization(tmp_path, name, clone):
    text = render(tmp_path, "dev.xml.j2", name, task_id="dev-1")
    assert f"git clone --no-checkout {clone} " in text
    create = text.split("<create><![CDATA[")[1].split("]]>")[0]
    assert ("--org https://dev.azure.com/contoso" in create) is (name == "az")


@pytest.mark.parametrize("name", ["gh", "az"])
def test_land_renders_no_foreign_provider_command(tmp_path, name):
    [block] = bash_blocks(render(tmp_path, "land.xml.j2", name))
    other = {"gh": " az ", "az": " gh "}[name]
    assert other not in f" {block} ".replace("\n", " ")


def test_no_setting_in_the_lite_skill_allows_an_ungated_merge() -> None:
    texts = [path for path in LITE.rglob("*") if path.suffix in {".md", ".j2", ".py", ".toml"}]
    assert texts and not [path for path in texts if "ungated" in path.read_text(encoding="utf-8").lower()]
