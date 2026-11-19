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

QA findings are fixed, then checked again. The QA template's pour block pours each finding as a `stage:fix` bead
carrying the dev template's `branch` (`fix/<id>`) and `stack_bead`, together with `<id>-qa`, the QA bead that re-checks
the fix. A blocking finding and its re-check block the sprint bead, so the sprint lands only after the fix passes QA,
and its land then targets the fix layer on top; a non-blocking one and its re-check block the phase bead.

No lite step closes the phase root, and the phase cron stops only when it is closed. Once every land bead is closed
and no dev, fix, QA or land bead or task is open, the cron reports to `lead`, once, the stack top to confirm merged
and the `bd close` commands for the phase's remaining open beads and then the root.
