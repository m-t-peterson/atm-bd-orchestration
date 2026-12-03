"""Exercise lite decisions with real wheel facts and controlled inputs."""
import json
import re
import subprocess
from pathlib import Path

import atm_bd_types as T
import pytest
from atm_bd_core.collect.provider import assignment_provider, resolve_provider
from atm_bd_core.execute import Ledger, dedupe
from atm_bd_types._native import _stack
from lite_helpers import LEAD, QA, bead, layer, load_hook, phase_file

CRON = load_hook("atm-bd-cron")
PARAMS = T.Params([("qa_agent", QA), ("qa_template", "templates/qa.xml.j2"), ("dev_agent", "dev"),
                   ("dev_template", "templates/dev.xml.j2"), ("lead", LEAD),
                   ("land_template", "templates/land.xml.j2")])
HEAD = "a" * 40


def facts(*ready, tasks=(), checks=T.CheckState.PASSING, head=HEAD, layers=True, repo=True, beads=None, top=None,
          repo_name="example/repo"):
    top = top or layer("work", HEAD, 42)
    stack = T.StackFact(bead("stack", stage=T.Stage.STACK), _stack([top] if layers else []), "main", None)
    phase = phase_file(lead=LEAD, repo=repo_name if repo else None)
    return T.PhaseFacts("bo", 0, phase, tasks=None if tasks is None else list(tasks),
                        beads=[bead("dev", branch="work")] if beads is None else beads,
                        ready=list(ready), stack=stack,
                        top_checks=None if checks is None else T.TopChecks(head, checks))


def test_qa_assignment_has_recorded_target():
    [action] = CRON.decide(facts(bead("qa", stage=T.Stage.QA, checked_bead="dev")), PARAMS)
    assert isinstance(action, T.Assign) and action.to == QA
    assert (action.vars.review.repo, action.vars.review.pr_number, action.vars.review.branch,
            action.vars.review.commit) == ("example/repo", 42, "work", HEAD)


def test_qa_without_checked_bead_reports_instead_of_choosing_closed_work():
    qa = bead("qa", stage=T.Stage.QA)
    closed = bead("dev", T.Status.CLOSED, branch="work")
    [action] = CRON.decide(facts(qa, beads=[closed]), PARAMS)
    assert isinstance(action, T.Report) and action.key == "cron:review:qa"


def test_no_assignment_when_task_read_fails_or_task_already_exists():
    qa = bead("qa", stage=T.Stage.QA, checked_bead="dev")
    assert CRON.decide(facts(qa, tasks=None), PARAMS) == []
    assert CRON.decide(facts(qa, tasks=[T.TaskFact("qa", QA, T.TaskState.ACTIVE, "qa")]), PARAMS) == []
    assert CRON.decide(facts(qa, tasks=[T.TaskFact("dev", "dev", T.TaskState.ACTIVE, "dev")]), PARAMS) == []


def test_land_waits_for_open_qa_task_in_same_sprint():
    landing = bead("land", stage=T.Stage.LAND, sprint="sprint")
    qa = bead("qa", stage=T.Stage.QA, sprint="sprint")
    task = T.TaskFact("qa", QA, T.TaskState.ACTIVE, "qa")
    assert CRON.decide(facts(landing, tasks=[task], beads=[qa]), PARAMS) == []


@pytest.mark.parametrize("state", [T.TaskState.ASSIGNED, T.TaskState.ACTIVE])
def test_land_waits_for_qa_task_that_is_not_complete(state):
    landing = bead("land", stage=T.Stage.LAND, sprint="sprint")
    qa = bead("qa", T.Status.CLOSED, stage=T.Stage.QA, sprint="sprint")
    task = T.TaskFact("qa", QA, state, "qa")
    assert CRON.decide(facts(landing, tasks=[task], beads=[qa]), PARAMS) == []


def test_land_is_assigned_after_its_sprint_qa_task_completed():
    landing = bead("land", stage=T.Stage.LAND, sprint="sprint")
    qa = bead("qa", T.Status.CLOSED, stage=T.Stage.QA, sprint="sprint")
    other = bead("other-qa", stage=T.Stage.QA, sprint="other")
    task = T.TaskFact("qa", QA, T.TaskState.COMPLETE, "qa")
    [action] = CRON.decide(facts(landing, tasks=[task], beads=[qa, other]), PARAMS)
    assert isinstance(action, T.Assign) and action.to == LEAD and action.bead_id == "land"


def test_land_waits_for_open_qa_bead_of_its_sprint_without_a_task():
    landing = bead("land", stage=T.Stage.LAND, sprint="sprint")
    qa = bead("qa", stage=T.Stage.QA, sprint="sprint")
    assert CRON.decide(facts(landing, beads=[qa]), PARAMS) == []


def test_completed_task_still_dedupes_its_bead_and_does_not_hold_qa():
    qa = bead("qa", stage=T.Stage.QA, checked_bead="dev")
    done = T.TaskFact("dev", "dev", T.TaskState.COMPLETE, "dev")
    [action] = CRON.decide(facts(qa, tasks=[done]), PARAMS)
    assert isinstance(action, T.Assign) and action.bead_id == "qa"
    assert CRON.decide(facts(qa, tasks=[T.TaskFact("qa", QA, T.TaskState.COMPLETE, "qa")]), PARAMS) == []


@pytest.mark.parametrize("state,head,expected", [(T.CheckState.PENDING, HEAD, None),
    (T.CheckState.NONE, HEAD, "no-check"), (T.CheckState.PASSING, "b" * 40, None),
    (T.CheckState.FAILING, HEAD, "report"), (T.CheckState.PASSING, HEAD, "assign"), (None, HEAD, None)])
def test_land_requires_passing_ci_on_exact_head(state, head, expected):
    actions = CRON.decide(facts(bead("land", stage=T.Stage.LAND), checks=state, head=head), PARAMS)
    if expected is None:
        assert actions == []
    elif expected == "report":
        assert len(actions) == 1 and isinstance(actions[0], T.Report) and actions[0].key == "cron:ci:land"
    elif expected == "no-check":  # a layer with no blocking check never turns green; say so instead of waiting
        assert len(actions) == 1 and isinstance(actions[0], T.Report) and actions[0].key.startswith("cron:no-blocking-check:")
        assert "LAND.NO_BLOCKING_CHECK" in actions[0].text
    else:
        assert len(actions) == 1 and isinstance(actions[0], T.Assign)


def test_a_pr_with_no_blocking_check_is_reported_once_and_never_assigned():
    tick = facts(bead("land", stage=T.Stage.LAND), checks=T.CheckState.NONE, head=HEAD)
    [first], [second] = CRON.decide(tick, PARAMS), CRON.decide(tick, PARAMS)
    assert isinstance(first, T.Report) and first == second  # one stable key per PR across ticks
    assert re.search(r"PR #\d+", first.text) and "blocking branch policy" in first.text
    assert dedupe([first], [], Ledger()).actions == [first]
    assert dedupe([first], [first.key], Ledger()).actions == []  # the tick's reported state holds it


@pytest.mark.parametrize("repo,layers", [(False, True), (True, False)])
def test_land_without_target_reports(repo, layers):
    [action] = CRON.decide(facts(bead("land", stage=T.Stage.LAND), repo=repo, layers=layers), PARAMS)
    assert isinstance(action, T.Report) and action.key == "cron:review:land"


@pytest.mark.parametrize(("provider_name", "repo"), [("gh", "example/repo"), ("az", "example/project/repo")])
@pytest.mark.parametrize("stage", [T.Stage.DEV, T.Stage.FIX, T.Stage.QA, T.Stage.LAND])
def test_decision_vars_strictly_render_assignment(tmp_path, stage, provider_name, repo):
    [action] = CRON.decide(facts(bead("task", stage=stage, checked_bead="dev"), repo_name=repo), PARAMS)
    template = Path(__file__).resolve().parents[2] / "skills/atm-bd-lite" / action.template
    values = {"task_id": action.vars.task_id, "phase": action.vars.phase, "profile": action.vars.profile}
    if action.vars.review is not None:
        review = action.vars.review
        values.update(repo=review.repo, pr_number=review.pr_number, branch=review.branch, commit=review.commit)
    provider, issue = resolve_provider(None, provider_name, repo)
    assert provider is not None and issue is None
    values["provider"] = assignment_provider(provider)  # what the tick's Executor adds to every Assign
    source = template.read_text()
    match = re.search(r"^required_variables:\s*\[([^]]*)\]$", source, re.MULTILINE)
    assert match is not None
    required = {item.strip() for item in match.group(1).split(",")}
    assert {key for key in required if not key.startswith("provider.")} == set(values)
    assert {key.removeprefix("provider.") for key in required if key.startswith("provider.")} <= set(values["provider"])
    var_file = tmp_path / "vars.json"
    var_file.write_text(json.dumps(values))
    rendered = subprocess.run(["sc-compose", "render", "--root", str(template.parent), "--strict", "--file", str(template),
                               "--var-file", str(var_file)], capture_output=True, text=True, check=True, timeout=10).stdout
    if provider_name == "az":
        assert "github" not in rendered.lower() and re.search(r"\bgh ", rendered) is None


@pytest.mark.parametrize("branch,pr", [("", 42), ("work", 0)])
def test_land_missing_branch_or_pr_reports(branch, pr):
    [action] = CRON.decide(facts(bead("land", stage=T.Stage.LAND), top=layer(branch, HEAD, pr)), PARAMS)
    assert isinstance(action, T.Report) and action.key == "cron:review:land"


FIX_LAYER = layer("fix/F-1", "f" * 40, 43, "work")
LANDING = bead("land", stage=T.Stage.LAND, sprint="sprint")


def test_fix_bead_is_dev_work_with_the_dev_template():
    fix = bead("F-1", stage=T.Stage.FIX, branch="fix/F-1", stack_bead="stack", sprint="sprint")
    [action] = CRON.decide(facts(fix), PARAMS)
    assert isinstance(action, T.Assign)
    assert (action.to, action.bead_id, action.template) == ("dev", "F-1", "templates/dev.xml.j2")
    assert action.vars.review is None


def test_fix_with_a_task_is_not_assigned_again():
    fix = bead("F-1", stage=T.Stage.FIX, branch="fix/F-1", stack_bead="stack")
    task = T.TaskFact("F-1", "dev", T.TaskState.COMPLETE, "F-1")
    assert CRON.decide(facts(fix, tasks=[task]), PARAMS) == []


def after_fix(ready, *beads, tasks=(), checks_head="f" * 40):
    """Facts once a fix layer is stacked on the sprint's dev layer."""
    stack = T.StackFact(bead("stack", stage=T.Stage.STACK), _stack([layer("work", HEAD, 42), FIX_LAYER]), "main", None)
    return T.PhaseFacts("bo", 0, phase_file(lead=LEAD), tasks=list(tasks), beads=list(beads), ready=[ready],
                        stack=stack, top_checks=T.TopChecks(checks_head, T.CheckState.PASSING))


def test_recheck_qa_reviews_the_fix_layer_once_the_fix_task_is_done():
    recheck = bead("F-1-qa", stage=T.Stage.QA, checked_bead="F-1", sprint="sprint")
    fix = bead("F-1", T.Status.CLOSED, stage=T.Stage.FIX, branch="fix/F-1", stack_bead="stack")
    running = T.TaskFact("F-1", "dev", T.TaskState.ACTIVE, "F-1")
    assert CRON.decide(after_fix(recheck, fix, tasks=[running]), PARAMS) == []
    [action] = CRON.decide(after_fix(recheck, fix), PARAMS)
    assert isinstance(action, T.Assign) and action.to == QA and action.bead_id == "F-1-qa"
    review = action.vars.review
    assert (review.pr_number, review.branch, review.commit) == (43, "fix/F-1", "f" * 40)


def test_land_waits_for_the_recheck_of_a_fix_in_its_sprint():
    qa = bead("qa", T.Status.CLOSED, stage=T.Stage.QA, sprint="sprint", checked_bead="dev")
    recheck = bead("F-1-qa", stage=T.Stage.QA, sprint="sprint", checked_bead="F-1")
    assert CRON.decide(after_fix(LANDING, qa, recheck), PARAMS) == []


def test_land_after_a_passed_fix_starts_its_cascade_on_the_stack_top():
    """Land is assigned on the top layer, the start of its cascade; land.xml.j2 merges each layer into its base."""
    qa = bead("qa", T.Status.CLOSED, stage=T.Stage.QA, sprint="sprint", checked_bead="dev")
    recheck = bead("F-1-qa", T.Status.CLOSED, stage=T.Stage.QA, sprint="sprint", checked_bead="F-1")
    done = [T.TaskFact("qa", QA, T.TaskState.COMPLETE, "qa"), T.TaskFact("F-1-qa", QA, T.TaskState.COMPLETE, "F-1-qa")]
    [action] = CRON.decide(after_fix(LANDING, qa, recheck, tasks=done), PARAMS)
    assert isinstance(action, T.Assign) and action.to == LEAD and action.bead_id == "land"
    assert action.template == "templates/land.xml.j2"
    review = action.vars.review
    assert (review.pr_number, review.branch, review.commit) == (43, "fix/F-1", "f" * 40)
    assert CRON.decide(after_fix(LANDING, qa, recheck, tasks=done, checks_head=HEAD), PARAMS) == []


NON_BLOCKING_FIX = bead("F-2", T.Status.CLOSED, stage=T.Stage.FIX, branch="fix/F-2", stack_bead="stack", sprint="sprint")


def test_non_blocking_recheck_does_not_hold_land():
    qa = bead("qa", T.Status.CLOSED, stage=T.Stage.QA, sprint="sprint", checked_bead="dev")
    recheck = bead("F-2-qa", stage=T.Stage.QA, sprint="sprint", checked_bead="F-2", blocks_ids=["atm-phase-bo"])
    [action] = CRON.decide(after_fix(LANDING, qa, NON_BLOCKING_FIX, recheck), PARAMS)
    assert isinstance(action, T.Assign) and action.bead_id == "land"


def test_blocking_recheck_still_holds_land():
    qa = bead("qa", T.Status.CLOSED, stage=T.Stage.QA, sprint="sprint", checked_bead="dev")
    recheck = bead("F-2-qa", stage=T.Stage.QA, sprint="sprint", checked_bead="F-2", blocks_ids=["sprint"])
    assert CRON.decide(after_fix(LANDING, qa, NON_BLOCKING_FIX, recheck), PARAMS) == []


def chain(rounds):
    """dev -> qa finds F-1; each F-n-qa re-check finds F-(n+1); every fix is blocked by the QA bead that found it."""
    beads = [bead("dev", T.Status.CLOSED, branch="work"),
             bead("qa", T.Status.CLOSED, stage=T.Stage.QA, sprint="s-1", checked_bead="dev", blocks_ids=["F-1"])]
    for n in range(1, rounds + 1):
        beads.append(bead(f"F-{n}", T.Status.CLOSED, stage=T.Stage.FIX, branch=f"fix/F-{n}", stack_bead="stack",
                          sprint="s-1"))
        beads.append(bead(f"F-{n}-qa", T.Status.CLOSED, stage=T.Stage.QA, sprint="s-1", checked_bead=f"F-{n}",
                          blocks_ids=[f"F-{n + 1}"]))
    return beads


@pytest.mark.parametrize("rounds", [1, 2, 3])
def test_fix_within_the_round_cap_is_assigned(rounds):
    fix = bead(f"F-{rounds}", stage=T.Stage.FIX, branch=f"fix/F-{rounds}", stack_bead="stack", sprint="s-1")
    [action] = CRON.decide(facts(fix, beads=chain(rounds - 1)), PARAMS)
    assert isinstance(action, T.Assign) and action.bead_id == f"F-{rounds}"


def test_fix_past_the_round_cap_is_reported_once_not_assigned():
    assert CRON.ROUND_CAP == 3
    fix = bead("F-4", stage=T.Stage.FIX, branch="fix/F-4", stack_bead="stack", sprint="s-1")
    [report] = CRON.decide(facts(fix, beads=chain(3)), PARAMS)
    assert isinstance(report, T.Report)
    assert (report.key, report.queue, report.bead_id) == ("cron:fix-round-cap:F-4", "fix", "F-4")
    assert report.text.startswith("FIX.ROUND_CAP: F-4 would be fix round 4") and "cap 3" in report.text
    assert "Next:" in report.text


def test_merge_style_is_one_constant_beside_the_round_cap():
    source = Path(CRON.__file__).read_text()
    assert CRON.MERGE_STYLE == "--merge"
    assert source.count("--merge") == 1 and re.search(r'^MERGE_STYLE = "--merge"', source, re.MULTILINE)


ROOT = "atm-phase-bo"
CLOSED = T.Status.CLOSED


def landed(*beads, tasks=(), root=ROOT):
    phase = phase_file(lead=LEAD, root=root)
    stack = T.StackFact(bead("stack", stage=T.Stage.STACK), _stack([layer("work", HEAD, 42), FIX_LAYER]), "main", None)
    return T.PhaseFacts("bo", 0, phase, tasks=list(tasks), beads=list(beads), ready=[], stack=stack,
                        top_checks=T.TopChecks("f" * 40, T.CheckState.PASSING))


def finished_phase(**changed):
    beads = {"root": bead(ROOT, stage=T.Stage.OTHER), "sprint": bead("s-1", stage=T.Stage.OTHER),
             "stack": bead("stack", stage=T.Stage.STACK), "dev": bead("dev", CLOSED),
             "qa": bead("qa", CLOSED, stage=T.Stage.QA, sprint="s-1"),
             "fix": bead("F-1", CLOSED, stage=T.Stage.FIX, sprint="s-1"),
             "recheck": bead("F-1-qa", CLOSED, stage=T.Stage.QA, sprint="s-1"),
             "land": bead("land", CLOSED, stage=T.Stage.LAND, sprint="s-1")}
    beads.update(changed)
    return [item for item in beads.values() if item is not None]


def test_last_land_closed_reports_once_how_to_close_the_phase_root():
    [report] = CRON.decide(landed(*finished_phase(), tasks=[T.TaskFact("land", LEAD, T.TaskState.COMPLETE, "land")]),
                           PARAMS)
    assert isinstance(report, T.Report)
    assert (report.key, report.queue, report.bead_id) == (f"cron:phase-landed:{ROOT}", "phase", ROOT)
    assert "`bd close s-1 stack`, then `bd close atm-phase-bo`" in report.text
    assert "cascaded the stack down to main" in report.text and "bottom layer work (PR #42)" in report.text


@pytest.mark.parametrize("changed,tasks,root", [
    ({"land": bead("land", stage=T.Stage.LAND, sprint="s-1")}, (), ROOT),
    ({"fix": bead("F-1", stage=T.Stage.FIX, sprint="s-1")}, (), ROOT),
    ({"recheck": bead("F-1-qa", T.Status.IN_PROGRESS, stage=T.Stage.QA, sprint="s-1")}, (), ROOT),
    ({}, (T.TaskFact("land", LEAD, T.TaskState.ACTIVE, "land"),), ROOT),
    ({"root": bead(ROOT, CLOSED, stage=T.Stage.OTHER)}, (), ROOT),
    ({"land": None}, (), ROOT),
    ({}, (), None),
], ids=["land-open", "fix-open", "recheck-running", "land-task-open", "root-closed", "no-land", "no-root"])
def test_phase_landed_waits_for_every_bead_and_task(changed, tasks, root):
    assert CRON.decide(landed(*finished_phase(**changed), tasks=tasks, root=root), PARAMS) == []


def test_phase_landed_needs_the_bead_read():
    facts = landed(*finished_phase())
    unread = T.PhaseFacts("bo", 0, facts.phase_file, tasks=[], beads=None, ready=[], stack=facts.stack,
                          top_checks=facts.top_checks)
    assert CRON.decide(unread, PARAMS) == []
