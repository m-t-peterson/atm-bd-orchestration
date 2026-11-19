"""The QA and land assignments render the selected provider's commands, and the land block runs them.

The land block runs under bash against fake `gh`, `az`, `atm` and `sleep` commands (the other provider's CLI fails
loudly): no network, no waits.
"""
import json
import os
import re
import subprocess
from pathlib import Path

import pytest
from atm_bd_core.collect.provider import assignment_provider, resolve_provider

TEMPLATES = Path(__file__).resolve().parents[2] / "skills" / "atm-bd-lite" / "templates"
HEAD = "a" * 40
MERGE = "b" * 40
REPOS = {"gh": "owner/repo", "az": "contoso/Fabrikam/web"}
PASSING = {"gh": '["SUCCESS","SKIPPED"]', "az": '["approved","notApplicable"]'}
PENDING = {"gh": '["SUCCESS","IN_PROGRESS"]', "az": '["approved","running"]'}
MERGED_LATER = {"gh": ["", MERGE], "az": ["", MERGE]}

FAKE_PROVIDER = r"""#!/bin/bash
case "$*" in
  *"pr merge"*|*"pr update"*) kind=merge ;;
  *"policy list"*|*statusCheckRollup*) kind=checks ;;
  *mergeCommit*|*"status =="*) kind=merged ;;
  *headRefOid*|*lastMergeSourceCommit*) kind=head ;;
  *) echo "unexpected provider command: $*" >&2; exit 64 ;;
esac
printf '%s %s\n' "$(basename "$0")" "$*" >> "$FAKE_STATE/calls"
n=$(( $(cat "$FAKE_STATE/$kind.n" 2>/dev/null || echo 0) + 1 ))
echo "$n" > "$FAKE_STATE/$kind.n"
last=$(wc -l < "$FAKE_STATE/$kind")
[ "$n" -gt "$last" ] && n=$last
sed -n "${n}p" "$FAKE_STATE/$kind"
"""
FAKE_ATM = '#!/bin/bash\nprintf \'%s\\n\' "$*" >> "$FAKE_STATE/atm"\ncat >> "$FAKE_STATE/atm-stdin"\n'
FAKE_SLEEP = '#!/bin/bash\nprintf \'%s\\n\' "$*" >> "$FAKE_STATE/sleep"\n'
FOREIGN = '#!/bin/bash\necho "foreign provider command: $0 $*" >&2\nexit 97\n'


def provider_vars(name: str) -> dict[str, str]:
    provider, issue = resolve_provider(None, name, REPOS[name])
    assert provider is not None and issue is None
    return assignment_provider(provider)


def render(tmp_path: Path, template: str, name: str) -> str:
    values = {"task_id": "land-1", "phase": "bo", "profile": "lite", "repo": REPOS[name], "pr_number": 42,
              "branch": "work", "commit": HEAD, "provider": provider_vars(name)}
    var_file = tmp_path / f"{template}-{name}.json"
    var_file.write_text(json.dumps(values))
    return subprocess.run(["sc-compose", "render", "--root", str(TEMPLATES), "--strict", "--file",
                           str(TEMPLATES / template), "--var-file", str(var_file)],
                          capture_output=True, text=True, check=True, timeout=10).stdout


def land(tmp_path: Path, name: str, head: list[str], checks: list[str], merged: list[str]):
    block = re.search(r"```bash\n(.*?)\n```\n", render(tmp_path, "land.xml.j2", name), re.DOTALL)
    assert block is not None
    state, bin_dir = tmp_path / "state", tmp_path / "bin"
    state.mkdir()
    bin_dir.mkdir()
    for kind, lines in (("head", head), ("checks", checks), ("merged", merged), ("merge", [""])):
        (state / kind).write_text("".join(f"{line}\n" for line in lines))
    foreign = "az" if name == "gh" else "gh"
    for tool, body in ((name, FAKE_PROVIDER), (foreign, FOREIGN), ("atm", FAKE_ATM), ("sleep", FAKE_SLEEP)):
        (bin_dir / tool).write_text(body)
        (bin_dir / tool).chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "FAKE_STATE": str(state)}
    result = subprocess.run(["bash", "-c", block.group(1)], env=env, capture_output=True, text=True, timeout=10,
                            check=False)

    def read(file: str) -> str:
        path = state / file
        return path.read_text() if path.exists() else ""
    return result, read


@pytest.mark.parametrize("name", ["gh", "az"])
def test_land_merges_then_waits_bounded_for_the_merge_commit(tmp_path, name):
    result, read = land(tmp_path, name, [HEAD], [PASSING[name]], MERGED_LATER[name])
    assert result.returncode == 0, result.stderr
    calls = read("calls").splitlines()
    assert [line.split(" ", 1)[0] for line in calls] == [name] * len(calls)
    assert sum(" merge " in line or " update " in line for line in calls) == 1
    assert read("atm") == "task close land-1 completed --stdin\n"
    assert f'{{"merged":"{MERGE}"}}' in read("atm-stdin")
    assert read("sleep") == "5\n"


@pytest.mark.parametrize("name", ["gh", "az"])
@pytest.mark.parametrize("case", ["pending", "head-moved", "no-checks"])
def test_land_refuses_without_merging_unless_head_and_checks_pass(tmp_path, name, case):
    head = [HEAD, "c" * 40] if case == "head-moved" else [HEAD]
    checks = {"pending": PENDING[name], "head-moved": PASSING[name], "no-checks": "[]"}[case]
    result, read = land(tmp_path, name, head, [checks], [MERGE])
    assert result.returncode == 0, result.stderr
    assert not any(" merge " in line or " update " in line for line in read("calls").splitlines())
    assert read("atm") == "task close land-1 refused --stdin\n"
    assert read("sleep") == ""


@pytest.mark.parametrize("name", ["gh", "az"])
def test_land_readback_is_bounded_and_never_closes_unmerged(tmp_path, name):
    result, read = land(tmp_path, name, [HEAD], [PASSING[name]], [""])
    assert result.returncode != 0
    assert sum(" merge " in line or " update " in line for line in read("calls").splitlines()) == 1
    assert len(read("sleep").splitlines()) == 11
    assert read("atm") == ""


def test_qa_names_the_provider_commands(tmp_path):
    gh = render(tmp_path, "qa.xml.j2", "gh")
    assert "inspect the\n    stack using the installed sc-gh-stack-view skill." in gh
    assert "head `gh pr view 42 --json headRefOid --jq .headRefOid --repo owner/repo`" in gh
    az = render(tmp_path, "qa.xml.j2", "az")
    assert "inspect the\n    stack. Read" in az
    assert ("checks `az repos pr policy list --id 42 --query '[?configuration.isBlocking].status' --output json "
            "--org https://dev.azure.com/contoso`") in az
    assert "github" not in az.lower() and re.search(r"\bgh ", az) is None and "sc-gh-stack-view" not in az


def test_land_renders_no_foreign_provider_command(tmp_path):
    assert "gh pr merge \"$PR\" --merge --repo owner/repo" in render(tmp_path, "land.xml.j2", "gh")
    az = render(tmp_path, "land.xml.j2", "az")
    assert ('az repos pr update --id "$PR" --status completed --squash false --output none '
            "--org https://dev.azure.com/contoso") in az
    assert "github" not in az.lower() and re.search(r"\bgh ", az) is None
