# This branch is a bounded fork: `m-t-peterson/atm-bd-orchestration` `radiant/lite-azure-pin`

This branch is not a release of `atm-bd-orchestration`. It is the union of Radiant's open pull requests to
`randlee/atm-bd-orchestration` that add Azure DevOps support to the lite profile, so that one Radiant lite team can run
them before they are merged:

| Pull request | Branch (on this fork only) | What it carries |
|---|---|---|
| A | `radiant/azure-origin-console-installer` | The console loads a non-GitHub origin with GitHub reads off, and installed lite phases; the full installer reads Azure DevOps origins (#512) |
| C-core | `radiant/core-azure-repo-forms` (on v0.21.0 `2915271e`) | C's non-lite part: `REPO_FORMS`/`split_repo`, `providers.toml`, the tick, the profile installer and their `core/tests`; goes to `randlee/atm-bd-orchestration` |
| B | `radiant/lite-fix-and-land` | Lite QA findings fixed and re-checked; land cascades a multi-layer stack to the trunk (U1, U2, U10) |
| C (C-lite is its lite paths) | `radiant/lite-provider-commands` (on B) | Lite runs on Azure DevOps: the provider's commands in every assignment, a head-bound merge, refused failed completions, an honest Azure gate (U3-U6) |

Since Rand's v0.21.0 (`2915271e`) moved atm-bd-lite to `randlee/atm-bd`, the pull requests are split: A (rebased on
v0.21.0) and C's core part (`radiant/core-azure-repo-forms`) go to `randlee/atm-bd-orchestration`; B and C's lite part
are held for `randlee/atm-bd` until lite lands on its `main`. This union stays on `c74672b8` (release 0.20.2), the last
release that ships lite, because it is what Radiant's lite team runs.

The union adds one test that only it can hold, `plugins/atm-bd-orchestration/core/tests/collect/test_repo_form_equivalence.py`
(the full installer's `origin_slug` against core's `split_repo` and the console), offered with C's core part.

A live lite land on Azure DevOps (HitlCore, 2026-12-03) found three defects in the previous pin, `bb50673a`. C-core, C and
this union now carry their fixes (C-core only the core part): `az repos pr create` names `--project` and `--repository`; the az
merge PATCHes the repository-scoped pull request route with `az rest`, since `az devops invoke` resolves `pullRequests` to
a GET-only project route; and land polls again for a merge commit that reads back after the completed state, instead of
stopping at once with `LAND.MERGE_UNCONFIRMED`. The parts in lite's files are C's and are held with C-lite.

## Do not upgrade a checkout that uses this pin to v0.21.0 or later

atm-bd-orchestration v0.21.0's installer deletes an installed atm-bd-lite copy whose `SKILL.md` version is at or below
0.21.0 (commit `456d5483`). A checkout installed from this branch carries such a copy, so running the v0.21.0 (or later)
installer there removes the lite profile the team runs. Move the lite pin only to a rebased union or to a release that
ships the equivalent, never by upgrading the pack in place.

## The exception and its end

Radiant's rule is that every change to this pack goes upstream as a proposal and no patched copy is kept
(REQ-SAF-0006). This branch is the one bounded exception, sc-radiant ADR-SYS-0055:

- **What is pinned.** Only this branch's tip, the commit that last changes this file and nothing else, by Radiant's lite team (`atm-bd-orchestration-lite`
  in sc-radiant's `tools/registry.json`, an `unreleased-commit:` pin naming ADR-SYS-0055). Radiant's other teams stay
  on Rand's releases.
- **Where it lives.** Only on this fork, which holds only branches A, C-core, B and C (C-lite is C's lite paths) and this union branch
  (`radiant/azure-origin-console-installer`, `radiant/core-azure-repo-forms`, `radiant/lite-fix-and-land`,
  `radiant/lite-provider-commands`, `radiant/lite-azure-pin`). Nothing is pushed to
  `randlee/atm-bd-orchestration`; the changes reach it only as the pull requests above.
- **Lifecycle.** The union stays on release 0.20.2 (`c74672b8`), the last `atm-bd-orchestration` release that ships
  lite, and is never rebased onto an `atm-bd-orchestration` release at or above v0.21.0: that installer deletes an
  installed lite copy (sc-radiant ADR-SYS-0055, REQ-SAF-0006, and its `05-upstream-integration.md` lite row). Once Rand
  merges the pull requests or ships an equivalent release, the lite team is repinned to that release, this fork is
  deleted, and the exception ends (sc-radiant ANC-018).
