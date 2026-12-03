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
`<primary>` with the phase repository, `<phase>` with the phase name, and `<repo>` with its provider repository:

```sh
uv run --project <checkout>/plugins/atm-bd-orchestration/core python -m atm_bd_core.install \
  <checkout>/plugins/atm-bd-orchestration/skills/atm-bd-lite/profile.toml <primary> <phase> \
  --checkout <checkout> --repo <repo>
```

`<repo>` is `owner/name` on GitHub and `organization/project/repository` on Azure DevOps (for
`https://dev.azure.com/RadiantDev/RadiantSource/_git/HitlCore`, `RadiantDev/RadiantSource/HitlCore`). The installer
checks it against the phase's provider: the phase file's `provider`, else the provider of the primary checkout's origin.

The installer registers all three hooks and the phase cron using generated launchers and verifies the registrations.

The dev, fix, QA and land assignments render the phase provider's commands (clone, pull request reads, merge, merge
state, merged readback and commit parents) from `core/atm_bd_core/providers.toml`, named for the phase file's `repo`
and resolved once per tick; a `repo` not in the provider's form is reported with the provider's own error. On Azure
DevOps the land gate is the pull request's blocking branch policies: a build policy's `rejected` fails, another
policy's `rejected` (a reviewer policy, say) waits on that policy, and land is assigned once every blocking policy is
`approved`. A pull request with no blocking check is reported once (`LAND.NO_BLOCKING_CHECK`, naming the PR) and land
is not assigned; no setting merges a pull request without a passing check.

The profile policy routes QA to `quality-mgr` with `templates/qa.xml.j2`.

The phase cron (`scripts/atm-bd-cron.py`) assigns each ready bead once. Dev and fix beads go to `dev_agent` with
`dev_template`, each stacked as a new layer; QA beads go to `qa_agent` with `qa_template`, on the layer of the bead
they check; a land bead goes to `lead` with `land_template`, on the stack top, once the top's CI passes and every QA
bead of its sprint that holds land is closed with no open task. The re-check of a non-blocking finding blocks the
phase bead, not the sprint bead, so it does not hold land.

Land cascades the stack down to the trunk: it merges the top layer's PR into the layer below, then each PR into its
own base, and finally the bottom PR into the trunk. Before the first merge it records each layer's reviewed head on the
land bead (`reviewed_heads`). Each merge is bound to the head land expects: the reviewed head, or, once the layer above
has merged into this layer's branch, the merge commit that step produced, which must have the reviewed head as a
parent. On GitHub the bound is `gh pr merge --match-head-commit`; on Azure DevOps land completes the pull request with
`lastMergeSourceCommit` set to that head and explicit completion options (a merge commit, no policy bypass), so it
inherits no merge strategy or bypass, and a completion that fails (`mergeStatus` `conflicts` or `rejectedByPolicy`)
stops the cascade instead of being polled. Land then waits for that PR's own checks and merges only when at least one check is reported and every check
passes; there is no setting that merges a layer without a passing check. The merge style is `MERGE_STYLE` in
`scripts/atm-bd-cron.py`, the one place it is defined; land and QA read it there. Any refusal stops the cascade with one
report that names a stable code (`LAND.FOREIGN_HEAD`, `LAND.NOT_DESCENDANT`, `LAND.CHECK_FAILED`,
`LAND.NO_BLOCKING_CHECK`, `LAND.CONFLICT`, `LAND.REJECTED`, `LAND.MERGE_UNCONFIRMED`), the failed invariant, the
stopped layer, the layers already merged and the next action; nothing below the stopped layer is touched. The land bead
reopens and is assigned again; the re-run skips the merged layers and resumes at the highest unmerged one, taking its
expected head from the merge commit the layer above produced.

QA findings are fixed, then checked again. The QA template's pour block pours each finding as a `stage:fix` bead
carrying the dev template's `branch` (`fix/<id>`) and `stack_bead`, together with `<id>-qa`, the QA bead that re-checks
the fix. A blocking finding and its re-check block the sprint bead, so the sprint lands only after the fix passes QA,
and its land cascade then starts at the fix layer on top; a non-blocking one and its re-check block the phase bead.
Each fix is also blocked by the QA bead that found it, which is how the cron counts fix rounds: a fix past `ROUND_CAP`
(3, in `scripts/atm-bd-cron.py`) is reported once (`FIX.ROUND_CAP`) and not assigned. A finding id names one finding
across every round: the pour block stops with `FINDING.ID_REPEATED` when an id already exists and this QA bead did not
pour it. The close hook checks each finding's fix (`branch` `fix/<id>`, `stack_bead`) and its `<id>-qa` re-check
(`checked_bead`, blocking the same bead) and refreshes both before it closes the QA bead. A QA bead given back
reports once (`QA.REOPENED`) that its sprint's land waits for it.

No lite step closes the phase root, and the phase cron stops only when it is closed. Once every land bead is closed
and no dev, fix, QA or land bead or task is open, the cron reports to `lead`, once, the stack's bottom layer to confirm
merged into the trunk and the `bd close` commands for the phase's remaining open beads and then the root.
