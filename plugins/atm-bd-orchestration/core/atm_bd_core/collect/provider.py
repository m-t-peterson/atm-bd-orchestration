"""Provider reads: command names and remote matching live in providers.toml."""

import json
import re
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

from atm_bd_types import CheckState, CollectError, FactKind, PrBase, TopChecks

from ._errors import READ_ERRORS


# The repository spelling each provider's commands and clone URL take: owner/name on GitHub, and
# organization/project/repository on Azure DevOps (https://dev.azure.com/{organization}/{project}/_git/{repository}).
REPO_FORMS = {"gh": "owner/name", "az": "organization/project/repository"}
_REPO_PART = re.compile(r"[A-Za-z0-9_.-]+")


def _table():
    with (Path(__file__).parent.parent / "providers.toml").open("rb") as stream:
        return tomllib.load(stream)


def valid_repo(name, repo):
    """True when `repo` is spelled in the provider's form, one name per `/`-separated part."""
    form = REPO_FORMS.get(name)
    parts = repo.split("/") if isinstance(repo, str) else []
    return (form is not None and len(parts) == form.count("/") + 1
            and all(_REPO_PART.fullmatch(part) for part in parts))


def remote_provider(remote, table=None):
    """The name of the provider whose hosts match the remote URL (HTTPS, ssh:// or scp-like), else None."""
    table = _table() if table is None else table
    remote = remote.strip().lower()
    host = urlsplit(remote).hostname if "://" in remote else remote.split("@")[-1].split(":")[0]
    return next((name for name, provider in table.items()
                 if host and any(host == item or host.endswith("." + item) for item in provider["hosts"])), None)


def resolve_provider(runner, configured, repo=None):
    try:
        table = _table()
    except READ_ERRORS as error:
        return None, f"Cannot load provider command table: {error}"
    def qualified(provider):
        selected = dict(provider)
        if repo and selected.get("repo_args"):
            suffix = [part.replace("{repo}", repo) for part in selected["repo_args"]]
            for key in ("head", "checks", "base"):
                selected[key] = [*selected[key], *suffix]
        return selected

    if configured:
        if configured in table:
            return qualified(table[configured]), None
        return None, f"Unknown provider {configured!r}; set provider in the phase file."
    argv = ["git", "remote", "get-url", "origin"]
    try:
        result = runner.run(argv, None)
        if result.code:
            raise ValueError(result.stderr or f"exit {result.code}")
        remote = result.stdout.strip().lower()
        name = remote_provider(remote, table)
        if name is None:
            raise ValueError(f"unrecognized remote {remote!r}")
        return qualified(table[name]), None
    except READ_ERRORS as error:
        return None, f"{error}; set provider in the phase file."


def _argv(provider, key, pr):
    return [part.replace("{pr}", str(pr)) for part in provider[key]]


def _run(runner, provider, key, pr):
    result = runner.run(_argv(provider, key, pr), None)
    if result.code:
        raise ValueError(result.stderr or f"exit {result.code}")
    return result.stdout


def top_checks(runner, provider, layer):
    argv = _argv(provider, "head", layer.pr)
    try:
        head = _run(runner, provider, "head", layer.pr).strip()
        if head.lower() != layer.head.lower():
            raise ValueError(f"pull request head {head!r} differs from recorded head {layer.head}")
        argv = _argv(provider, "checks", layer.pr)
        states = json.loads(_run(runner, provider, "checks", layer.pr))
        argv = _argv(provider, "head", layer.pr)
        if _run(runner, provider, "head", layer.pr).strip().lower() != layer.head.lower():
            raise ValueError("pull request head changed during check collection")
        if not isinstance(states, list) or any(not isinstance(state, str) for state in states):
            raise ValueError("expected list of check states")
        states = [state.lower() for state in states]
        known = set(provider["failing"]) | set(provider["pending"]) | set(provider["passing"])
        if any(state not in known for state in states):
            raise ValueError(f"unknown check states: {states}")
        if any(state in provider["failing"] for state in states):
            state = CheckState.FAILING
        elif any(state in provider["pending"] for state in states):
            state = CheckState.PENDING
        elif not states:
            state = CheckState.NONE
        elif all(state in provider["passing"] for state in states):
            state = CheckState.PASSING
        else:
            raise ValueError(f"unknown check states: {states}")
        return TopChecks(layer.head, state), None
    except READ_ERRORS as error:
        return None, CollectError(FactKind.TOP_CHECKS, argv, str(error), "Check provider access and retry.")


def pr_bases(runner, provider, layers):
    bases = []
    for layer in layers:
        argv = _argv(provider, "base", layer.pr)
        try:
            base = _run(runner, provider, "base", layer.pr).strip().removeprefix(provider["base_prefix"])
            if not base:
                raise ValueError("empty pull request base")
            bases.append(PrBase(layer.pr, base))
        except READ_ERRORS as error:
            return None, CollectError(FactKind.PR_BASES, argv, str(error), "Check provider access and retry.")
    return bases, None
