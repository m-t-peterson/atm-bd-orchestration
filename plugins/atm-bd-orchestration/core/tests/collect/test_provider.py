import json
import shlex
from pathlib import Path
from types import SimpleNamespace
import tomllib
from urllib.parse import quote

import jmespath
import pytest
from atm_bd_core.collect.provider import (REPO_FORMS, assignment_provider, pr_bases, remote_provider,
                                          resolve_provider, split_repo, top_checks, valid_repo)
from atm_bd_types import CheckState, FactKind


PROVIDERS_TOML = Path(__file__).resolve().parents[2] / "atm_bd_core" / "providers.toml"
PROVIDER_KEYS = frozenset({"repo_args", "unqualified", "base_prefix", "failing", "pending", "passing", "open_state", "merged_state",
                           "conflicted", "rejected", "hosts", "clone_url", "stack_skill", "create", "checks", "base",
                           "head", "state", "merge", "merge_body", "merged", "merge_state", "parents"})
AZ_CHECKS_QUERY = "map(&((configuration.type.displayName == 'Build' || status != 'rejected') && status || 'waiting'), [?configuration.isBlocking])"
ALLOWED_PROVIDER_KEYS = {"gh": PROVIDER_KEYS, "az": PROVIDER_KEYS}


def _assert_provider_keys(provider_name: str, provider: dict[str, object]) -> None:
    allowed = ALLOWED_PROVIDER_KEYS[provider_name]
    keys = set(provider)
    unexpected = keys - allowed
    missing = allowed - keys
    assert not unexpected, (
        f"{provider_name} provider has unsupported keys {sorted(unexpected)}; "
        "transport and payload are not supported provider fields"
    )
    assert not missing, f"{provider_name} provider is missing required keys {sorted(missing)}"


def test_shipped_provider_table_has_only_allowed_keys() -> None:
    providers = tomllib.loads(PROVIDERS_TOML.read_text(encoding="utf-8"))
    assert set(providers) == set(ALLOWED_PROVIDER_KEYS)
    for provider_name, provider in providers.items():
        _assert_provider_keys(provider_name, provider)


@pytest.mark.parametrize("forbidden_key", ["transport", "payload"])
def test_provider_key_guard_rejects_reintroduced_transport_and_payload(forbidden_key: str) -> None:
    providers = tomllib.loads(PROVIDERS_TOML.read_text(encoding="utf-8"))
    mutated = {**providers["gh"], forbidden_key: {"kind": "file"}}
    with pytest.raises(AssertionError, match=forbidden_key):
        _assert_provider_keys("gh", mutated)


@pytest.mark.parametrize(("remote", "head_argv", "checks_argv", "base_argv", "check_state", "base_response"), [
    ("https://github.com/example/repo.git",
     ["gh", "pr", "view", "5", "--json", "headRefOid", "--jq", ".headRefOid"],
     ["gh", "pr", "view", "5", "--json", "statusCheckRollup", "--jq", "[.statusCheckRollup[] | .conclusion // .state // .status]"],
     ["gh", "pr", "view", "5", "--json", "baseRefName", "--jq", ".baseRefName"], "success", "main"),
    ("https://dev.azure.com/example/repo",
     ["az", "repos", "pr", "show", "--id", "5", "--query", "lastMergeSourceCommit.commitId", "--output", "tsv"],
     ["az", "repos", "pr", "policy", "list", "--id", "5", "--query", AZ_CHECKS_QUERY, "--output", "json"],
     ["az", "repos", "pr", "show", "--id", "5", "--query", "targetRefName", "--output", "tsv"], "approved", "refs/heads/main"),
])
def test_provider_commands_and_check_states(recorded_runner, remote, head_argv, checks_argv, base_argv, check_state, base_response):
    discover = recorded_runner({"stdout": remote})
    provider, error = resolve_provider(discover, None)
    assert provider is not None and error is None
    assert discover.calls == [(["git", "remote", "get-url", "origin"], None)]
    head = "a" * 40
    layer = SimpleNamespace(pr=5, head=head)
    runner = recorded_runner({"stdout": head}, {"stdout": f'["{check_state}"]'}, {"stdout": head})
    result, error = top_checks(runner, provider, layer)
    assert result is not None and error is None and result.state == CheckState.PASSING
    assert runner.calls == [(head_argv, None), (checks_argv, None), (head_argv, None)]
    runner = recorded_runner({"stdout": base_response + "\n"})
    result, error = pr_bases(runner, provider, [layer])
    assert result is not None and error is None and result[0].base == "main"
    assert runner.calls == [(base_argv, None)]
    runner = recorded_runner({"stdout": head}, {"code": 1, "stderr": "unavailable"})
    result, error = top_checks(runner, provider, layer)
    assert result is None and error is not None and error.kind == FactKind.TOP_CHECKS
    assert runner.calls == [(head_argv, None), (checks_argv, None)]
    runner = recorded_runner({"code": 1, "stderr": "unavailable"})
    result, error = pr_bases(runner, provider, [layer])
    assert result is None and error is not None and error.kind == FactKind.PR_BASES
    assert runner.calls == [(base_argv, None)]


def test_unknown_provider_remote(recorded_runner):
    runner = recorded_runner({"stdout": "https://unknown.example/repo"})
    provider, error = resolve_provider(runner, None)
    assert provider is None and error is not None and "unknown.example" in error
    assert runner.calls == [(["git", "remote", "get-url", "origin"], None)]


def test_checks_rejects_head_mismatch(recorded_runner):
    discover = recorded_runner({"stdout": "https://github.com/example/repo"})
    selected, error = resolve_provider(discover, None)
    assert selected is not None and error is None
    layer = SimpleNamespace(pr=5, head="a" * 40)
    runner = recorded_runner({"stdout": "b" * 40})
    value, error = top_checks(runner, selected, layer)
    assert value is None and error is not None and error.kind == FactKind.TOP_CHECKS
    assert "differs" in error.message
    assert runner.calls == [(["gh", "pr", "view", "5", "--json", "headRefOid", "--jq", ".headRefOid"], None)]


def test_provider_states_are_isolated_and_unknown_fails_closed(recorded_runner):
    layer = SimpleNamespace(pr=5, head="a" * 40)
    for remote, valid, pending, failing, foreign in [
        ("https://github.com/example/repo", "success", "queued", "timed_out", "succeeded"),
        ("https://dev.azure.com/example/repo", "approved", "queued", "rejected", "success"),
    ]:
        provider, error = resolve_provider(recorded_runner({"stdout": remote}), None)
        assert provider is not None and error is None
        for state, expected in [(valid, CheckState.PASSING), (pending, CheckState.PENDING),
                                (failing, CheckState.FAILING)]:
            runner = recorded_runner({"stdout": layer.head}, {"stdout": f'["{state}"]'}, {"stdout": layer.head})
            value, error = top_checks(runner, provider, layer)
            assert value is not None and error is None and value.state == expected
        for states in (f'["{foreign}"]', '["pending", "not-a-real-state"]'):
            runner = recorded_runner({"stdout": layer.head}, {"stdout": states}, {"stdout": layer.head})
            value, error = top_checks(runner, provider, layer)
            assert value is None and error is not None and error.kind == FactKind.TOP_CHECKS
            assert "unknown check states" in error.message
        runner = recorded_runner({"stdout": layer.head}, {"stdout": "[]"}, {"stdout": layer.head})
        value, error = top_checks(runner, provider, layer)
        assert value is not None and error is None and value.state == CheckState.NONE


def test_base_prefix_is_provider_specific(recorded_runner):
    layer = SimpleNamespace(pr=5)
    for remote, expected in [
        ("https://github.com/example/repo", "refs/heads/main"),
        ("https://dev.azure.com/example/repo", "main"),
    ]:
        provider, error = resolve_provider(recorded_runner({"stdout": remote}), None)
        assert provider is not None and error is None
        bases, error = pr_bases(recorded_runner({"stdout": "refs/heads/main"}), provider, [layer])
        assert bases is not None and error is None and bases[0].base == expected


def test_github_reads_use_configured_repository(recorded_runner):
    provider, error = resolve_provider(recorded_runner(), "gh", "owner/other-repo")
    assert provider is not None and error is None
    layer = SimpleNamespace(pr=5, head="a" * 40)
    runner = recorded_runner({"stdout": layer.head}, {"stdout": '["success"]'}, {"stdout": layer.head},
                             {"stdout": "main"})
    checks, error = top_checks(runner, provider, layer)
    assert error is None and checks.state == CheckState.PASSING
    bases, error = pr_bases(runner, provider, [layer])
    assert bases is not None and error is None and bases[0].base == "main"
    assert all(argv[-2:] == ["--repo", "owner/other-repo"] for argv, _ in runner.calls)


@pytest.mark.parametrize("step", ["first-head", "checks", "last-head", "base"])
def test_provider_failure_reports_exact_executed_argv(recorded_runner, step):
    provider, error = resolve_provider(recorded_runner(), "gh", "owner/other-repo")
    assert provider is not None and error is None
    layer = SimpleNamespace(pr=42, head="a" * 40)
    ok_head = {"stdout": layer.head}
    ok_checks = {"stdout": '["success"]'}
    failed = {"code": 1, "stderr": "unavailable"}
    responses = {
        "first-head": [failed],
        "checks": [ok_head, failed],
        "last-head": [ok_head, ok_checks, failed],
        "base": [failed],
    }
    runner = recorded_runner(*responses[step])
    value, error = (pr_bases(runner, provider, [layer]) if step == "base"
                    else top_checks(runner, provider, layer))
    assert value is None and error is not None
    assert error.argv == runner.calls[-1][0]
    assert "42" in error.argv and error.argv[-2:] == ["--repo", "owner/other-repo"]


@pytest.mark.parametrize(("remote", "expected"), [
    ("https://github.com/owner/repo.git", "gh"),
    ("git@github.com:owner/repo.git", "gh"),
    ("ssh://git@github.com/owner/repo.git", "gh"),
    ("https://dev.azure.com/RadiantDev/RadiantSource/_git/HitlCore", "az"),
    ("https://RadiantDev@dev.azure.com/RadiantDev/RadiantSource/_git/HitlCore", "az"),
    ("git@ssh.dev.azure.com:v3/RadiantDev/RadiantSource/HitlCore", "az"),
    ("https://radiantdev.visualstudio.com/RadiantSource/_git/HitlCore", "az"),
    ("RadiantDev@vs-ssh.visualstudio.com:v3/RadiantDev/RadiantSource/HitlCore", "az"),
    ("https://gitlab.example/group/project.git", None),
    ("", None),
])
def test_remote_provider_matches_each_origin_form(remote, expected):
    assert remote_provider(remote) == expected


@pytest.mark.parametrize(("name", "repo", "expected"), [
    ("gh", "owner/repo", True), ("gh", "org/project/repo", False), ("gh", "owner", False),
    ("az", "org/project/repo", True), ("az", "project/repo", False), ("az", "org/project/repo/x", False),
    ("az", "org/my project/repo", True), ("az", "org/my  project/repo", True), ("az", "org/my project /repo", False),
    ("az", "org//repo", False), ("other", "owner/repo", False),
])
def test_valid_repo_takes_each_providers_form(name, repo, expected):
    assert valid_repo(name, repo) is expected


def test_every_shipped_provider_names_its_repo_form():
    assert set(REPO_FORMS) == set(tomllib.loads(PROVIDERS_TOML.read_text(encoding="utf-8")))


@pytest.mark.parametrize(("states", "expected"), [
    (["approved"], CheckState.PASSING),
    (["approved", "waiting"], CheckState.PENDING),  # a non-build blocking policy's rejected, reported as waiting
    (["approved", "queued"], CheckState.PENDING),
    (["running"], CheckState.PENDING),
    (["approved", "rejected", "running"], CheckState.FAILING),
    (["broken"], CheckState.FAILING),
    ([], CheckState.NONE),
])
def test_azure_policy_evaluations_map_to_check_states(recorded_runner, states, expected):
    provider, error = resolve_provider(recorded_runner(), "az")
    assert provider is not None and error is None
    layer = SimpleNamespace(pr=7, head="a" * 40)
    runner = recorded_runner({"stdout": layer.head}, {"stdout": json.dumps(states)}, {"stdout": layer.head})
    value, error = top_checks(runner, provider, layer)
    assert error is None and value is not None and value.state == expected


def _policy(status, *, build=False, blocking=True):
    """One `az repos pr policy list` evaluation, reduced to the fields the shipped query reads."""
    return {"status": status, "configuration": {"isBlocking": blocking,
                                                "type": {"displayName": "Build" if build else "Minimum number of reviewers"}}}


@pytest.mark.parametrize(("evaluations", "mapped", "expected"), [
    ([_policy("rejected", build=True)], ["rejected"], CheckState.FAILING),  # a failed Build policy
    ([_policy("rejected")], ["waiting"], CheckState.PENDING),  # a rejecting reviewer is still waiting, not a failure
    ([_policy("rejected", build=True), _policy("rejected")], ["rejected", "waiting"], CheckState.FAILING),
    ([_policy("approved", build=True), _policy("approved")], ["approved", "approved"], CheckState.PASSING),
    ([_policy("approved", build=True), _policy("running", build=True), _policy("queued")],
     ["approved", "running", "queued"], CheckState.PENDING),
    ([_policy("rejected", build=True, blocking=False), _policy("rejected", blocking=False)], [], CheckState.NONE),
    ([_policy("approved", build=True), _policy("rejected", blocking=False)], ["approved"], CheckState.PASSING),
    ([], [], CheckState.NONE),
])
def test_the_shipped_azure_checks_query_maps_policy_evaluations_to_check_states(recorded_runner, evaluations, mapped,
                                                                              expected):
    """Applies the query providers.toml ships (the string az hands to its JMESPath evaluator) to sample policy
    evaluations, then feeds its output to top_checks: a Build rejected is failing, any other blocking policy's
    rejected is waiting, and a non-blocking policy is left out."""
    provider, error = resolve_provider(recorded_runner(), "az")
    assert provider is not None and error is None
    argv = provider["checks"]
    query = argv[argv.index("--query") + 1]
    assert query == AZ_CHECKS_QUERY
    output = jmespath.search(query, evaluations)
    assert output == mapped
    layer = SimpleNamespace(pr=7, head="a" * 40)
    runner = recorded_runner({"stdout": layer.head}, {"stdout": json.dumps(output)}, {"stdout": layer.head})
    value, error = top_checks(runner, provider, layer)
    assert error is None and value is not None and value.state == expected


def test_azure_reads_name_the_configured_organization(recorded_runner):
    provider, error = resolve_provider(recorded_runner(), "az", "contoso/Fabrikam/web-app")
    assert provider is not None and error is None
    assert provider["clone_url"] == "https://dev.azure.com/contoso/Fabrikam/_git/web-app"
    layer = SimpleNamespace(pr=7, head="a" * 40)
    runner = recorded_runner({"stdout": layer.head}, {"stdout": '["approved"]'}, {"stdout": layer.head},
                             {"stdout": "refs/heads/main"})
    checks, error = top_checks(runner, provider, layer)
    assert error is None and checks.state == CheckState.PASSING
    bases, error = pr_bases(runner, provider, [layer])
    assert bases is not None and error is None and bases[0].base == "main"
    assert runner.calls[1][0] == ["az", "repos", "pr", "policy", "list", "--id", "7", "--query", AZ_CHECKS_QUERY,
                                  "--output", "json", "--org", "https://dev.azure.com/contoso"]
    assert all(argv[-2:] == ["--org", "https://dev.azure.com/contoso"] for argv, _ in runner.calls)


@pytest.mark.parametrize(("name", "repo", "form"), [
    ("gh", "org/project/name", "is not owner/name"),
    ("gh", "owner", "is not owner/name"),
    ("az", "owner/repo", "is not organization/project/repository"),
    ("az", "org//name", "the project has an empty part"),
    ("az", "org/my%20project/name", "the project has the character '%'"),
    ("az", "org/ my project/name", "the project has the character ' '"),
    ("az", "org/my project /name", "the project has the character ' '"),
    ("az", "org/my%20project/name", "spaces between words"),
    ("az", "org/my project/bad name ", "the repository has the character ' '"),
    ("az", " my org/project/name", "the organization has the character ' '"),
    ("az", "my.org/project/name", "the organization has the character '.'"),
    ("az", "org/my:project/name", "the project has the character ':'"),
    ("gh", "my owner/name", "the owner has the character ' '"),
])
def test_repo_must_have_the_provider_form(recorded_runner, name, repo, form):
    provider, error = resolve_provider(recorded_runner(), name, repo)
    assert provider is None and error is not None
    assert form in error and "set repo in the phase file" in error
    remote = {"gh": "https://github.com/example/repo", "az": "https://dev.azure.com/example/p/_git/r"}[name]
    provider, error = resolve_provider(recorded_runner({"stdout": remote}), None, repo)
    assert provider is None and error is not None and form in error


def test_an_azure_project_with_a_space_is_accepted_and_percent_encoded_in_urls(recorded_runner):
    """j-1's origin_slug decodes My%20Project to org/My Project/repo; split_repo accepts that form (LEAD-002)."""
    assert split_repo("az", "contoso/My Project/web") == {"organization": "contoso", "project": "My Project",
                                                          "repository": "web"}
    assert valid_repo("az", "contoso/My Project/web") and not valid_repo("az", "contoso/My%20Project/web")
    provider, error = resolve_provider(recorded_runner(), "az", "contoso/My Project/web")
    assert error is None and provider is not None
    assert provider["clone_url"] == "https://dev.azure.com/contoso/My%20Project/_git/web"
    uri = provider["merge"][provider["merge"].index("--uri") + 1]
    assert uri == ("https://dev.azure.com/contoso/My%20Project/_apis/git/repositories/web/pullrequests/{pr}"
                   "?api-version=7.1")  # the URL is percent-encoded; no argv route parameter remains
    assert "--route-parameters" not in provider["merge"] and "--org" not in provider["merge"]
    assert provider["head"][-2:] == ["--org", "https://dev.azure.com/contoso"]
    assert " " not in assignment_provider(provider)["clone_url"].replace("'", "")


@pytest.mark.parametrize(("repo", "clone"), [
    ("contoso/My  Project/web", "https://dev.azure.com/contoso/My%20%20Project/_git/web"),
    ("contoso/Fabrikam/My Repo", "https://dev.azure.com/contoso/Fabrikam/_git/My%20Repo"),
    ("con toso/Fabrikam/web", "https://dev.azure.com/con%20toso/Fabrikam/_git/web"),
])
def test_split_repo_takes_the_azure_names_origin_slug_decodes(recorded_runner, repo, clone):
    """One grammar for an Azure DevOps name (LEAD-002 round 2): spaces between words, a run of them included, in any
    part, as j-1's origin_slug decodes each name of an origin (My%20%20Project is My  Project); never at either end."""
    assert "/".join(split_repo("az", repo).values()) == repo
    provider, error = resolve_provider(recorded_runner(), "az", repo)
    assert error is None and provider is not None and provider["clone_url"] == clone
    organization, project, repository = (quote(part, safe="") for part in repo.split("/"))
    assert provider["merge"][provider["merge"].index("--uri") + 1] == (
        f"https://dev.azure.com/{organization}/{project}/_apis/git/repositories/{repository}/pullrequests/{{pr}}"
        "?api-version=7.1")  # each name percent-encoded in the URL
    assert f"--repository '{repo.split('/')[2]}'" in provider["create"]  # create takes the decoded name


# Run-time words that sit inside one argv element rather than being one: az rest takes the pull request number in
# its URL and a body file as `@file`; the template fills them in the shell-joined command.
EMBEDDED = {("az", "merge", "pr"):
            "https://dev.azure.com/{organization}/{project}/_apis/git/repositories/{repository}/pullrequests/{pr}"
            "?api-version=7.1"}


def test_every_run_time_placeholder_is_a_whole_element_or_sits_in_its_one_expected_element():
    words = {"pr": ("head", "checks", "base", "state", "merge", "merged", "merge_state"), "sha": ("parents",),
             "commit": ("merge",)}
    for name, provider in tomllib.loads(PROVIDERS_TOML.read_text(encoding="utf-8")).items():
        for word, keys in words.items():
            for key in keys:
                argv = provider[key]
                hits = [part for part in argv if f"{{{word}}}" in part]
                if word == "commit" and name == "az":  # Azure binds the head in the PATCH body, not the argv
                    assert not hits and "{commit}" in provider["merge_body"], (name, key)
                    continue
                if word == "sha" and name == "gh":  # the REST path names the commit inside one argv element
                    assert hits == ["repos/{repo}/commits/{sha}"], (name, key)
                    continue
                if (name, key, word) in EMBEDDED:  # one element names the word inside it, exactly where listed
                    assert hits == [EMBEDDED[(name, key, word)]], (name, key)
                    continue
                # a whole element, or one Azure route parameter (commitId={sha})
                assert len(hits) == 1 and (hits[0] == f"{{{word}}}" or hits[0].endswith(f"={{{word}}}")), (name, key)
    # the other run-time words, `{body_file}` and `{merge_style}`, only in merge (and create's own placeholders)
    for name, provider in tomllib.loads(PROVIDERS_TOML.read_text(encoding="utf-8")).items():
        for key in ("head", "checks", "base", "state", "merged", "merge_state", "parents"):
            assert not [part for part in provider[key] if "{body_file}" in part or "{merge_style}" in part], (name, key)
    toml = tomllib.loads(PROVIDERS_TOML.read_text(encoding="utf-8"))
    assert "{merge_style}" in toml["gh"]["merge"] and "{body_file}" not in toml["gh"]["merge"]
    assert [part for part in toml["az"]["merge"] if "{body_file}" in part] == ["@{body_file}"]
    assert "{merge_style}" not in " ".join(toml["az"]["merge"])


@pytest.mark.parametrize(("name", "repo", "suffix", "foreign"), [
    ("gh", "owner/repo", ["--repo", "owner/repo"], ("az ", "azure")),
    ("az", "contoso/Fabrikam/web", ["--org", "https://dev.azure.com/contoso"], ("gh ", "github")),
])
def test_assignment_provider_gives_shell_ready_commands(recorded_runner, name, repo, suffix, foreign):
    table = tomllib.loads(PROVIDERS_TOML.read_text(encoding="utf-8"))[name]
    provider, error = resolve_provider(recorded_runner(), name, repo)
    assert provider is not None and error is None
    variables = assignment_provider(provider)
    assert set(variables) == {"create", "clone_url", "head", "checks", "base", "state", "merge", "merge_body",
                              "merged", "merge_state", "parents", "failing", "pending", "passing", "open_state",
                              "merged_state", "conflicted", "rejected", "base_prefix", "stack_skill"}
    assert "{repo_args}" not in variables["create"] and ("--org" in variables["create"]) is (name == "az")
    for key in ("head", "checks", "base", "state", "merge", "merged", "merge_state", "parents"):
        assert shlex.split(variables[key]) == provider[key], key
        assert (provider[key][-len(suffix):] == suffix) is (key not in table["unqualified"]), key
        assert not any(f"{{{field}}}" in variables[key] for field in ("repo", "owner", "name", "organization",
                                                                         "project", "repository")), key
    for key in ("failing", "pending", "passing", "open_state", "merged_state", "conflicted", "rejected"):
        assert json.loads(shlex.split(variables[key])[0]) == table[key]
    assert shlex.split(variables["clone_url"]) == [provider["clone_url"]]
    assert "{" not in variables["clone_url"]
    assert not any(word in value for value in variables.values() for word in foreign)
