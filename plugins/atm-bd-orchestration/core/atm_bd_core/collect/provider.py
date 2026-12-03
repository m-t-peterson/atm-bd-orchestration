"""Provider reads: command names and remote matching live in providers.toml."""

import json
import re
import shlex
import tomllib
from pathlib import Path
from urllib.parse import quote, urlsplit

from atm_bd_types import CheckState, CollectError, FactKind, PrBase, TopChecks

from ._errors import READ_ERRORS


# The repository spelling each provider's commands and clone URL take: owner/name on GitHub, and
# organization/project/repository on Azure DevOps (https://dev.azure.com/{organization}/{project}/_git/{repository}).
# The one owner of the Azure repo-form grammar: the installer, the tick and the assignment templates read it here.
REPO_FORMS: dict[str, tuple[str, ...]] = {"gh": ("owner", "name"), "az": ("organization", "project", "repository")}
_REPO_PART = re.compile(r"[A-Za-z0-9_.-]+")
# An Azure DevOps name may hold spaces between words (My Project, or My  Project), never at either end: the rule the
# full installer's origin_slug applies to each name it decodes from an origin (My%20Project). The decoded form is the
# one repo spelling, and every URL built from it percent-encodes the space.
_SPACED_PART = re.compile(r"[A-Za-z0-9_.-]+(?: +[A-Za-z0-9_.-]+)*")
_SPACED_FIELDS = {"az": REPO_FORMS["az"]}
# An Azure DevOps organization (or collection) never holds a '.', which origin_slug refuses there too.
_NO_DOT_FIELDS = {"az": ("organization",)}


def repo_form(name):
    """The spelling of a provider's repo form, such as `organization/project/repository`."""
    return "/".join(REPO_FORMS[name])


def split_repo(name, repo):
    """`repo` split into the named parts of the provider's form ({'owner': ..., 'name': ...} for gh). Raises
    ValueError with the provider's own message for an unknown provider, a wrong number of parts, or a part outside
    [A-Za-z0-9_.-] (an Azure DevOps name may also hold spaces between words, never at either end, as origin_slug
    decodes My%20Project, and an Azure organization holds no '.'; any other character, a percent-encoded one included,
    is named, not reinterpreted)."""
    if name not in REPO_FORMS:
        raise ValueError(f"unknown provider {name!r}; use one of {', '.join(REPO_FORMS)}")
    form = REPO_FORMS[name]
    parts = repo.split("/") if isinstance(repo, str) else []
    if len(parts) != len(form):
        raise ValueError(f"repo {repo!r} is not {repo_form(name)} for the {name} provider")
    for field, part in zip(form, parts):
        spaced = field in _SPACED_FIELDS.get(name, ())
        if not (_SPACED_PART if spaced else _REPO_PART).fullmatch(part):
            allowed_char = r"[A-Za-z0-9_. -]" if spaced else r"[A-Za-z0-9_.-]"
            bad = next((ch for ch in part if not re.fullmatch(allowed_char, ch)), "")
            if not bad and spaced and part:
                bad = " "  # a leading or trailing space
            what = f"the character {bad!r}" if bad else "an empty part"
            allowed = "letters, digits, '.', '_' and '-' only" + (" (and spaces between words)" if spaced else "")
            raise ValueError(f"repo {repo!r}: the {field} has {what}; {name} names it {repo_form(name)} with {allowed}")
        if field in _NO_DOT_FIELDS.get(name, ()) and "." in part:
            raise ValueError(f"repo {repo!r}: the {field} has the character '.'; {name} names it {repo_form(name)} with "
                             f"letters, digits, '_' and '-' in the {field} (and spaces between words)")
    return dict(zip(form, parts))


def _table():
    with (Path(__file__).parent.parent / "providers.toml").open("rb") as stream:
        return tomllib.load(stream)


def valid_repo(name, repo):
    """True when `repo` is spelled in the provider's form (split_repo accepts it)."""
    try:
        split_repo(name, repo)
    except ValueError:
        return False
    return True


def remote_provider(remote, table=None):
    """The name of the provider whose hosts match the remote URL (HTTPS, ssh:// or scp-like), else None."""
    table = _table() if table is None else table
    remote = remote.strip().lower()
    host = urlsplit(remote).hostname if "://" in remote else remote.split("@")[-1].split(":")[0]
    return next((name for name, provider in table.items()
                 if host and any(host == item or host.endswith("." + item) for item in provider["hosts"])), None)


# Commands that name the repository: the cron's reads and the assignments' reads, merge and readbacks.
REPO_COMMANDS = ("head", "checks", "base", "state", "merge", "merged", "merge_state", "parents")
# State lists an assignment receives as quoted JSON arrays.
STATE_LISTS = ("failing", "pending", "passing", "open_state", "merged_state", "conflicted", "rejected")


def _fill(text, fields):
    """Replace each `{field}` named in `fields` in one pass; other placeholders such as `{pr}` stay."""
    return re.sub(r"\{(\w+)\}", lambda match: fields.get(match[1], match[0]), text)


def _repo_fields(name, repo):
    """`repo` and each part of it named by REPO_FORMS, the placeholders of the provider's commands and clone URL."""
    return {"repo": repo, **split_repo(name, repo)}


def resolve_provider(runner, configured, repo=None):
    try:
        table = _table()
    except READ_ERRORS as error:
        return None, f"Cannot load provider command table: {error}"
    def qualified(name):
        selected = dict(table[name])
        if repo:
            fields = _repo_fields(name, repo)
            # A URL carries each part percent-encoded (My Project is My%20Project); an argv element or a route
            # parameter takes the decoded part as one whole element.
            url_fields = {key: quote(value, safe="/") for key, value in fields.items()}
            suffix = [_fill(part, url_fields if part.startswith("https://") else fields)
                      for part in selected.get("repo_args", [])]
            for key in REPO_COMMANDS:
                bare = key in selected.get("unqualified", [])  # a command that names the repository itself
                selected[key] = [_fill(part, url_fields if part.startswith("https://") else fields)
                                 for part in selected[key]] + ([] if bare else suffix)
            selected["clone_url"] = _fill(selected["clone_url"], url_fields)
            selected["create"] = _fill(selected["create"], {**fields, "repo_args": shlex.join(suffix)})
            selected["merge_body"] = _fill(selected["merge_body"], fields)
        return selected

    if configured:
        if configured not in table:
            return None, f"Unknown provider {configured!r}; set provider in the phase file."
        try:
            return qualified(configured), None
        except ValueError as error:
            return None, f"{error}; set repo in the phase file."
    argv = ["git", "remote", "get-url", "origin"]
    try:
        result = runner.run(argv, None)
        if result.code:
            raise ValueError(result.stderr or f"exit {result.code}")
        remote = result.stdout.strip().lower()
        name = remote_provider(remote, table)
        if name is None:
            raise ValueError(f"unrecognized remote {remote!r}")
        try:
            return qualified(name), None
        except ValueError as error:
            return None, f"{error}; set repo in the phase file."
    except READ_ERRORS as error:
        return None, f"{error}; set provider in the phase file."


def assignment_provider(provider):
    """The `provider` variable of an assignment, from a provider resolved with its repo: shell-ready command
    lines with the run-time words (`'{pr}'`, `'{commit}'`, `'{sha}'`, `'{body_file}'`, `'{merge_style}'`) left for the
    template to fill, each state list as a quoted JSON array, the merge request body (empty when the merge needs
    none), the clone URL, and the stack skill QA uses (empty when the provider has none)."""
    return {"create": provider["create"], "clone_url": shlex.quote(provider["clone_url"]),
            **{key: shlex.join(provider[key]) for key in REPO_COMMANDS},
            **{key: shlex.quote(json.dumps(provider[key])) for key in STATE_LISTS},
            "merge_body": shlex.quote(provider["merge_body"]), "base_prefix": shlex.quote(provider["base_prefix"]),
            "stack_skill": provider["stack_skill"]}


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
