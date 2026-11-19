import json
import shlex
from pathlib import Path
from types import SimpleNamespace
import tomllib

import pytest
from atm_bd_core.collect.provider import (REPO_FORMS, assignment_provider, pr_bases, remote_provider,
                                          resolve_provider, top_checks, valid_repo)
from atm_bd_types import CheckState, FactKind


PROVIDERS_TOML = Path(__file__).resolve().parents[2] / "atm_bd_core" / "providers.toml"
PROVIDER_KEYS = frozenset({"repo_args", "base_prefix", "failing", "pending", "passing", "hosts",
                           "clone_url", "stack_skill", "create", "checks", "base", "head", "merge", "merged"})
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
     ["az", "repos", "pr", "policy", "list", "--id", "5", "--query", "[?configuration.isBlocking].status", "--output",
      "json"],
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
    ("az", "org/my project/repo", False), ("az", "org//repo", False), ("other", "owner/repo", False),
])
def test_valid_repo_takes_each_providers_form(name, repo, expected):
    assert valid_repo(name, repo) is expected


def test_every_shipped_provider_names_its_repo_form():
    assert set(REPO_FORMS) == set(tomllib.loads(PROVIDERS_TOML.read_text(encoding="utf-8")))


@pytest.mark.parametrize(("states", "expected"), [
    (["approved"], CheckState.PASSING),
    (["approved", "notApplicable"], CheckState.PASSING),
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
    assert runner.calls[1][0] == ["az", "repos", "pr", "policy", "list", "--id", "7", "--query",
                                  "[?configuration.isBlocking].status", "--output", "json",
                                  "--org", "https://dev.azure.com/contoso"]
    assert all(argv[-2:] == ["--org", "https://dev.azure.com/contoso"] for argv, _ in runner.calls)


@pytest.mark.parametrize(("name", "repo", "form"), [
    ("gh", "org/project/name", "is not owner/name"),
    ("gh", "owner", "is not owner/name"),
    ("az", "owner/repo", "is not organization/project/repository"),
    ("az", "org//name", "is not organization/project/repository"),
    ("az", "org/my%20project/name", "is not organization/project/repository"),
])
def test_repo_must_have_the_provider_form(recorded_runner, name, repo, form):
    provider, error = resolve_provider(recorded_runner(), name, repo)
    assert provider is None and error is not None
    assert form in error and "set repo in the phase file" in error
    remote = {"gh": "https://github.com/example/repo", "az": "https://dev.azure.com/example/p/_git/r"}[name]
    provider, error = resolve_provider(recorded_runner({"stdout": remote}), None, repo)
    assert provider is None and error is not None and form in error


def test_every_pr_placeholder_is_a_whole_argv_element():
    for name, provider in tomllib.loads(PROVIDERS_TOML.read_text(encoding="utf-8")).items():
        for key in ("head", "checks", "base", "merge", "merged"):
            assert provider[key].count("{pr}") == 1, (name, key)
            assert all(part == "{pr}" or "{pr}" not in part for part in provider[key]), (name, key)


@pytest.mark.parametrize(("name", "repo", "suffix", "foreign"), [
    ("gh", "owner/repo", ["--repo", "owner/repo"], ("az ", "azure")),
    ("az", "contoso/Fabrikam/web", ["--org", "https://dev.azure.com/contoso"], ("gh ", "github")),
])
def test_assignment_provider_gives_shell_ready_commands(recorded_runner, name, repo, suffix, foreign):
    table = tomllib.loads(PROVIDERS_TOML.read_text(encoding="utf-8"))[name]
    provider, error = resolve_provider(recorded_runner(), name, repo)
    assert provider is not None and error is None
    variables = assignment_provider(provider)
    assert set(variables) == {"create", "clone_url", "head", "checks", "base", "merge", "merged", "passing",
                              "stack_skill"}
    assert variables["create"] == table["create"]
    for key in ("head", "checks", "base", "merge", "merged"):
        assert variables[key].count("'{pr}'") == 1
        assert shlex.split(variables[key]) == [*table[key], *suffix]
    assert json.loads(shlex.split(variables["passing"])[0]) == table["passing"]
    assert shlex.split(variables["clone_url"]) == [provider["clone_url"]]
    assert "{" not in variables["clone_url"]
    assert not any(word in value for value in variables.values() for word in foreign)
