---
name: atm-bd-lite
version: 0.20.2
description: Lightweight ATM Beads profile with task hooks and QA, without a sanity stage.
---

# atm-bd-lite

The lite profile provides the minimal ATM Beads workflow: task assignment, task start, and task close
hooks, followed by QA. It does not add a sanity stage. The profile manifest is `profile.toml`; hook
implementations and their behavior tests are kept under this skill.

Install the profile for a phase using a checkout of this repository. Replace `<checkout>` with that checkout,
`<primary>` with the phase repository, `<phase>` with the phase name, and `<owner/repo>` with its provider repository:

```sh
uv run --project <checkout>/plugins/atm-bd-orchestration/core python -m atm_bd_core.install \
  <checkout>/plugins/atm-bd-orchestration/skills/atm-bd-lite/profile.toml <primary> <phase> \
  --checkout <checkout> --repo <owner/repo>
```

The installer registers all three hooks and the phase cron using generated launchers and verifies the registrations.

The profile policy routes QA to `quality-mgr` with `templates/qa.xml.j2`.

The phase cron (`scripts/atm-bd-cron.py`) assigns each ready bead once. Dev and fix beads go to `dev_agent` with
`dev_template`, each stacked as a new layer; QA beads go to `qa_agent` with `qa_template`, on the layer of the bead
they check; a land bead goes to `lead` with `land_template`, on the stack top, once the top's CI passes and every QA
bead of its sprint is closed with no open task.

Land cascades the stack down to the trunk: it merges the top layer's PR into the layer below, then each PR into its
own base, and finally the bottom PR into the trunk. Before the first merge it records each layer's reviewed head on the
land bead (`reviewed_heads`). Each merge is bound to the head land expects: the reviewed head, or, once the layer above
has merged into this layer's branch, the merge commit that step produced, which must have the reviewed head as a
parent. Land then waits for that PR's own checks and merges only when at least one check is reported and every check
passes; there is no setting that merges a layer without a passing check. The merge style is `MERGE_STYLE` in
`scripts/atm-bd-cron.py`, the one place it is defined; land reads it there. Any refusal stops the cascade with one
report that names a stable code (`LAND.FOREIGN_HEAD`, `LAND.NOT_DESCENDANT`, `LAND.CHECK_FAILED`,
`LAND.NO_BLOCKING_CHECK`, `LAND.CONFLICT`, `LAND.REJECTED`, `LAND.MERGE_UNCONFIRMED`), the failed invariant, the
stopped layer, the layers already merged and the next action; nothing below the stopped layer is touched. The land bead
reopens and is assigned again; the re-run skips the merged layers and resumes at the highest unmerged one, taking its
expected head from the merge commit the layer above produced.

QA findings are fixed, then checked again. The QA template's pour block pours each finding as a `stage:fix` bead
carrying the dev template's `branch` (`fix/<id>`) and `stack_bead`, together with `<id>-qa`, the QA bead that re-checks
the fix. A blocking finding and its re-check block the sprint bead, so the sprint lands only after the fix passes QA,
and its land cascade then starts at the fix layer on top; a non-blocking one and its re-check block the phase bead.

No lite step closes the phase root, and the phase cron stops only when it is closed. Once every land bead is closed
and no dev, fix, QA or land bead or task is open, the cron reports to `lead`, once, the stack's bottom layer to confirm
merged into the trunk and the `bd close` commands for the phase's remaining open beads and then the root.
