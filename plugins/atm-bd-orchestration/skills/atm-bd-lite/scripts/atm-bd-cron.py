"""cron decide for lite (dev -> qa -> land; fix -> qa). Pure: facts in, actions out; the framework executes them.

intent.md, "The close contract": "When the dev bead closes the QA bead is released and is assigned by the
existing `atm task assign` path." Who and with what template: policy.toml params `qa_agent`, `qa_template`.
A fix bead (a finding the QA template's pour block poured) is work like a dev bead: `dev_agent` with `dev_template`,
stacked as a new layer. Its re-check QA bead, poured with it, is assigned like any QA bead once the fix closes.
Land is assigned on the stack top; `templates/land.xml.j2` cascades it down, each layer's PR into its own base and the
bottom PR into the trunk.
"""
TIMEOUT_MS = 2500
MERGE_STYLE = "--merge"  # the one merge style: land merges every layer with it and QA reviews for it

from atm_bd_types import (Action, Assign, AssignVars, CheckState, Params, PhaseFacts, Report, ReviewTarget, Stage, Status,
                          TaskState)

WORK = (Stage.DEV, Stage.FIX)


def decide(facts: PhaseFacts, params: Params) -> list[Action]:
    if facts.tasks is None:
        return []  # do not assign when the ATM task list is unavailable
    existing = {task.task_id for task in facts.tasks}
    running = {task.task_id for task in facts.tasks if task.state != TaskState.COMPLETE}
    actions: list[Action] = []
    for bead in facts.ready or []:
        if bead.id in existing or bead.status != Status.OPEN or bead.stage not in (*WORK, Stage.QA, Stage.LAND):
            continue
        if bead.stage == Stage.QA and bead.checked_bead in running:
            continue  # bead close may have journaled before its ATM close action failed
        if bead.stage == Stage.LAND:
            if facts.beads is None:
                continue  # cannot establish that QA tasks have finished
            if any(item.stage == Stage.QA and item.sprint == bead.sprint
                   and (item.id in running or item.status != Status.CLOSED) for item in facts.beads):
                continue  # a QA of this sprint has not finished: its bead is open or its task is not complete
        if bead.stage == Stage.QA:
            agent_key, template_key = "qa_agent", "qa_template"
        elif bead.stage in WORK:
            agent_key, template_key = "dev_agent", "dev_template"
        else:
            agent_key, template_key = "lead", "land_template"
        agent, template = params.text(agent_key), params.text(template_key)
        if not agent or not template:
            actions.append(Report(f"cron:params:{bead.id}", "config", bead.id,
                                  f"policy.toml requires {agent_key} and {template_key}."))
            continue
        if bead.stage in WORK:
            actions.append(Assign(f"assign:{bead.id}", agent, bead.id, template,
                                  AssignVars(bead.id, facts.phase, facts.phase_file.profile)))
            continue
        repo = facts.phase_file.key("repo")
        layers = [] if facts.stack is None else facts.stack.stack.layers
        dev = next((b for b in facts.beads or [] if b.id == bead.checked_bead), None)
        layer = (layers[-1] if layers and bead.stage == Stage.LAND else
                 next((item for item in layers if dev is not None and item.branch == dev.branch), None))
        if not repo or layer is None or not layer.pr or not layer.branch or not layer.head:
            actions.append(Report(f"cron:review:{bead.id}", "config", bead.id,
                                  "Missing repo, checked dev bead, or recorded review layer (branch, PR, head)."))
            continue
        if bead.stage == Stage.LAND:
            checks = facts.top_checks
            if checks is None or checks.head != layer.head:
                continue
            if checks.state == CheckState.FAILING:
                actions.append(Report(f"cron:ci:{bead.id}", "ci", bead.id,
                                      f"Top {layer.head} CI failing; fix on the stack top."))
                continue
            if checks.state != CheckState.PASSING:
                continue
        review = ReviewTarget(repo, layer.pr, layer.branch, layer.head)
        actions.append(Assign(f"assign:{bead.id}", agent, bead.id, template,
                              AssignVars(bead.id, facts.phase, facts.phase_file.profile, review)))
    if (landed := phase_landed(facts, running)) is not None:
        actions.append(landed)
    return actions


def phase_landed(facts: PhaseFacts, running: set[str]) -> Report | None:
    """Every land bead is closed and no dev, fix, QA or land bead or task is open: tell the lead, once, to close the
    phase root. No lite step closes it, and the phase cron stops only when it is closed."""
    root, beads = facts.phase_file.key("root"), facts.beads
    if not root or beads is None or running or any(bead.id == root and bead.status == Status.CLOSED for bead in beads):
        return None
    staged = [bead for bead in beads if bead.stage in (*WORK, Stage.QA, Stage.LAND)]
    if not any(bead.stage == Stage.LAND for bead in staged) or any(bead.status != Status.CLOSED for bead in staged):
        return None
    rest = " ".join(bead.id for bead in beads if bead.status != Status.CLOSED and bead.id != root)
    close = f"`bd close {rest}`, then `bd close {root}`" if rest else f"`bd close {root}`"
    layers = [] if facts.stack is None else facts.stack.stack.layers
    trunk = facts.stack.trunk if facts.stack is not None else "the trunk"
    bottom = f"bottom layer {layers[0].branch} (PR #{layers[0].pr})" if layers else "no recorded layer"
    return Report(f"cron:phase-landed:{root}", "phase", root,
                  f"Every land bead is closed and no dev, fix, QA or land bead is open; land cascaded the stack down "
                  f"to {trunk}, ending with its {bottom}. Confirm that PR merged into {trunk}, then close the phase: "
                  f"{close}. The phase cron stops when the root is closed.")
