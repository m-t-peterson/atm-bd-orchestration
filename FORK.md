# This branch is a bounded fork: `m-t-peterson/atm-bd-orchestration` `radiant/lite-azure-pin`

This branch is not a release of `atm-bd-orchestration`. It is the union of Radiant's open pull requests to
`randlee/atm-bd-orchestration` that add Azure DevOps support to the lite profile, so that one Radiant lite team can run
them before they are merged:

| Pull request | Branch (on this fork only) | What it carries |
|---|---|---|
| A | `radiant/azure-origin-console-installer` | The console loads a non-GitHub origin with GitHub reads off, and installed lite phases; the full installer reads Azure DevOps origins (#512) |
| B | `radiant/lite-fix-and-land` | Lite QA findings fixed and re-checked; land cascades a multi-layer stack to the trunk (U1, U2, U10) |
| C | `radiant/lite-provider-commands` (on B) | Lite runs on Azure DevOps: the provider's commands in every assignment, a head-bound merge, refused failed completions, an honest Azure gate (U3-U6) |

The union adds one test that only it can hold, `plugins/atm-bd-orchestration/core/tests/collect/test_repo_form_equivalence.py`
(the full installer's `origin_slug` against core's `split_repo` and the console), offered with C.

## The exception and its end

Radiant's rule is that every change to this pack goes upstream as a proposal and no patched copy is kept
(REQ-SAF-0006). This branch is the one bounded exception, sc-radiant ADR-SYS-0055:

- **What is pinned.** Only this branch's commit that adds this file, by Radiant's lite team (`atm-bd-orchestration-lite`
  in sc-radiant's `tools/registry.json`, an `unreleased-commit:` pin naming ADR-SYS-0055). Radiant's other teams stay
  on Rand's releases.
- **Where it lives.** Only on this fork, which holds only branches A, B, C and this union branch. Nothing is pushed to
  `randlee/atm-bd-orchestration`; the changes reach it only as the pull requests above.
- **Lifecycle.** While Rand's releases lack Azure DevOps support for the lite profile, this branch is kept and rebased
  onto each new release, and the lite pin moves to the rebased commit. Once Rand merges the pull requests or ships an
  equivalent release, the lite team is repinned to that release, this fork is deleted, and the exception ends
  (sc-radiant ANC-018).
