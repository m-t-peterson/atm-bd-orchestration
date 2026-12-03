from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from atm_bd_console.command import Output
from atm_bd_console.config import Caller, load_config, phase_caller, repo_root
from atm_bd_console.result import CommandFailed, ConfigInvalid, Err, IoFailed, Ok, Timeout


def _team_config(root) -> None:
    shutil.copytree(Path(__file__).parent / "fixtures/beads/repo", root, dirs_exist_ok=True)
    (root / ".atm.toml").write_text('[atm]\ndefault_team = "atm-dev"\n')
    subprocess.run(("git", "init", "-q", str(root)), check=True)
    subprocess.run(("git", "-C", str(root), "remote", "add", "origin", "https://github.com/example/repo.git"), check=True)


def test_repo_root_resolves_the_current_directory(monkeypatch, tmp_path) -> None:
    nested = tmp_path / "nested"
    nested.mkdir()
    monkeypatch.chdir(nested)
    assert repo_root() == nested.resolve()


def test_defaults_file_and_flags_have_documented_precedence(tmp_path) -> None:
    _team_config(tmp_path)
    default = load_config(tmp_path, "bh")
    assert isinstance(default, Ok)
    assert default == Ok(default.value.__class__("bh", "fenix", "atm-dev", "graphql", 60, False, False,
                                                  str(tmp_path), str(tmp_path / ".atm-bd/atm-bd/atm-phase-bh"),
                                                  code_root=str(tmp_path), github_repo="example/repo"))
    assert default.value.notification_sender == "atm-bd@tool"
    path = tmp_path / ".atm-bd"
    path.mkdir(exist_ok=True)
    (path / "console.toml").write_text("[console]\ngithub = 'rest'\ninterval = 90\n")
    loaded = load_config(tmp_path, "bh", github="off", interval_s=120, dry_run=True, no_fetch=True)
    assert isinstance(loaded, Ok)
    assert loaded == Ok(loaded.value.__class__("bh", "fenix", "atm-dev", "off", 120, True, True,
                                               str(tmp_path), str(tmp_path / ".atm-bd/atm-bd/atm-phase-bh"),
                                               code_root=str(tmp_path), github_repo="example/repo"))


def test_notification_sender_only_uses_repo_yaml_not_environment_or_console_toml(tmp_path, monkeypatch) -> None:
    _team_config(tmp_path)
    path = tmp_path / ".atm-bd" / "console.toml"
    path.parent.mkdir(exist_ok=True)
    path.write_text("[console]\nnotification_sender = 'wrong@source'\n")
    monkeypatch.setenv("ATM_IDENTITY", "wrong")
    monkeypatch.setenv("ATM_TEAM", "source")
    result = load_config(tmp_path, "bh")
    assert isinstance(result, Ok) and result.value.notification_sender == "atm-bd@tool"
    path = tmp_path / ".claude/project/atm-bd-orchestration.yaml"
    path.write_text('tool_identity: "notify@automation" # repo override\n')
    result = load_config(tmp_path, "bh")
    assert isinstance(result, Ok) and result.value.notification_sender == "notify@automation"

    for invalid in ("notify", "@tool", "notify@", "notify@tool@other", "bad name@tool", "42"):
        path.write_text(f"tool_identity: '{invalid}'\n")
        result = load_config(tmp_path, "bh")
        assert isinstance(result, Err) and isinstance(result.error, ConfigInvalid)
        assert result.error.key == "tool_identity"


def test_invalid_repository_yaml_is_a_typed_configuration_error(tmp_path) -> None:
    _team_config(tmp_path)
    path = tmp_path / ".claude/project/atm-bd-orchestration.yaml"
    path.write_text("tool_identity: [\n")
    result = load_config(tmp_path, "bh")
    assert isinstance(result, Err) and isinstance(result.error, ConfigInvalid)
    assert result.error.key == str(path)


def test_github_budget_configuration_and_validation(tmp_path) -> None:
    _team_config(tmp_path)
    path = tmp_path / ".atm-bd" / "console.toml"
    path.parent.mkdir(exist_ok=True)
    path.write_text("[console]\ngithub_poll_interval = 120\ngithub_quota_threshold = 70\n")
    result = load_config(tmp_path, "bh")
    assert isinstance(result, Ok)
    assert (result.value.github_poll_interval_s, result.value.github_quota_threshold) == (120, 70)
    overridden = load_config(tmp_path, "bh", github_poll_interval_s=30, github_quota_threshold=20)
    assert isinstance(overridden, Ok)
    assert (overridden.value.github_poll_interval_s, overridden.value.github_quota_threshold) == (30, 20)
    for value in (0, True):
        assert isinstance(load_config(tmp_path, "bh", github_poll_interval_s=value), Err)
    for value in (-1, 101):
        assert isinstance(load_config(tmp_path, "bh", github_quota_threshold=value), Err)


def test_code_checkout_override_uses_phase_path_and_explicit_github_identity(tmp_path, monkeypatch) -> None:
    beads_root, code_root = tmp_path / "atm-core", tmp_path / "atm-bd-orchestration"
    beads_root.mkdir()
    code_root.mkdir()
    _team_config(beads_root)
    phase = beads_root / ".atm-bd" / "phase-bh.toml"
    phase.write_text(phase.read_text().replace("[templates]", 'code_checkout = "../atm-bd-orchestration"\n\n[templates]'))
    calls = []

    def fake_run(argv, _fix, *, cwd, **_kwargs):
        calls.append((tuple(argv), Path(cwd)))
        if argv == ("git", "rev-parse", "--show-toplevel"):
            return Ok(Output(0, str(code_root.resolve())))
        if argv == ("git", "remote", "get-url", "origin"):
            return Ok(Output(0, "git@github.com:sample/code.git\n"))
        raise AssertionError(argv)

    monkeypatch.setattr("atm_bd_console.config.command.run", fake_run)
    loaded = load_config(beads_root, "bh")
    assert isinstance(loaded, Ok)
    assert loaded.value.repo_root == str(beads_root)
    assert loaded.value.state_dir == str(beads_root / ".atm-bd/atm-bd/atm-phase-bh")
    assert loaded.value.code_root == str(code_root.resolve())
    assert loaded.value.github_repo == "sample/code"
    assert calls == [
        (("git", "rev-parse", "--show-toplevel"), code_root.resolve()),
        (("git", "remote", "get-url", "origin"), code_root.resolve()),
    ]


def test_failed_toplevel_read_keeps_the_original_command_error(tmp_path, monkeypatch) -> None:
    _team_config(tmp_path)
    phase = tmp_path / ".atm-bd" / "phase-bh.toml"
    phase.write_text(phase.read_text().replace("[templates]", 'code_checkout = "../not-a-repo"\n\n[templates]'))

    def fake_run(argv, _fix, **_kwargs):
        assert argv == ("git", "rev-parse", "--show-toplevel")
        return Err(CommandFailed("command_failed", argv, 128, "not a git repository", "fix it"))

    monkeypatch.setattr("atm_bd_console.config.command.run", fake_run)
    result = load_config(tmp_path, "bh")
    # The original command error reaches the caller unchanged (argv, code, stderr), not a re-invented ConfigInvalid.
    assert result == Err(CommandFailed("command_failed", ("git", "rev-parse", "--show-toplevel"), 128,
                                       "not a git repository", "fix it"))


def test_timed_out_toplevel_read_keeps_its_timeout_error(tmp_path, monkeypatch) -> None:
    _team_config(tmp_path)
    timeout = Timeout("timeout", ("git", "rev-parse", "--show-toplevel"), 20, "retry")
    monkeypatch.setattr("atm_bd_console.config.command.run", lambda *_a, **_k: Err(timeout))
    assert load_config(tmp_path, "bh") == Err(timeout)


def test_non_github_origin_is_a_named_configuration_error(tmp_path, monkeypatch) -> None:
    _team_config(tmp_path)
    calls = []

    def fake_run(argv, _fix, *, cwd, **_kwargs):
        calls.append(argv)
        if argv == ("git", "rev-parse", "--show-toplevel"):
            return Ok(Output(0, str(Path(cwd).resolve())))
        return Ok(Output(0, "https://gitlab.example/group/project.git\n"))

    monkeypatch.setattr("atm_bd_console.config.command.run", fake_run)
    result = load_config(tmp_path, "bh")
    assert isinstance(result, Err) and isinstance(result.error, ConfigInvalid)
    assert result.error.key == "code_checkout.origin"
    assert "GitHub repository URL" in result.error.fix
    assert calls == [("git", "rev-parse", "--show-toplevel"), ("git", "remote", "get-url", "origin")]


def test_missing_origin_keeps_the_original_command_error(tmp_path, monkeypatch) -> None:
    _team_config(tmp_path)

    def fake_run(argv, _fix, *, cwd, **_kwargs):
        if argv == ("git", "rev-parse", "--show-toplevel"):
            return Ok(Output(0, str(Path(cwd).resolve())))
        return Err(missing)

    missing = CommandFailed("command_failed", ("git", "remote", "get-url", "origin"), 2, "no such remote: origin", "set origin")
    monkeypatch.setattr("atm_bd_console.config.command.run", fake_run)
    result = load_config(tmp_path, "bh")
    # The original error (argv, code, stderr) is kept, not re-invented as ConfigInvalid.
    assert result == Err(missing)


def test_invalid_github_and_short_interval_name_key_value_and_fix(tmp_path) -> None:
    _team_config(tmp_path)
    for text, key, value, allowed in (
        ("[console]\ngithub = 'broken'\n", "github", "'broken'", "graphql, rest, or off"),
        ("[console]\ninterval = 5\n", "interval", "5", "at least 10 seconds"),
    ):
        (tmp_path / ".atm-bd").mkdir(exist_ok=True)
        (tmp_path / ".atm-bd" / "console.toml").write_text(text)
        result = load_config(tmp_path, "bh")
        assert isinstance(result, Err) and isinstance(result.error, ConfigInvalid)
        assert result.error.key == key and result.error.value == value and allowed in result.error.fix


def test_malformed_console_toml_is_config_invalid_naming_the_file(tmp_path) -> None:
    _team_config(tmp_path)
    (tmp_path / ".atm-bd").mkdir(exist_ok=True)
    path = tmp_path / ".atm-bd" / "console.toml"
    path.write_text("[console\ngithub = ")
    result = load_config(tmp_path, "bh")
    assert isinstance(result, Err) and isinstance(result.error, ConfigInvalid)
    assert result.error.key == str(path) and result.error.value
    assert "graphql, rest, or off" in result.error.fix and "at least 10" in result.error.fix


def test_undecodable_console_toml_is_a_typed_io_error(tmp_path) -> None:
    _team_config(tmp_path)
    (tmp_path / ".atm-bd").mkdir(exist_ok=True)
    (tmp_path / ".atm-bd" / "console.toml").write_bytes(b"\xff\xfe not utf-8")
    result = load_config(tmp_path, "bh")
    assert isinstance(result, Err) and isinstance(result.error, IoFailed)
    assert result.error.path == str(tmp_path / ".atm-bd" / "console.toml")


def _lead_only_phase(tmp_path) -> None:
    (tmp_path / ".atm-bd").mkdir(exist_ok=True)
    (tmp_path / ".atm-bd" / "phase-bh.toml").write_text('lead = "fenix"\n')


def _no_team_fix(tmp_path) -> str:
    return f'add team = "<ATM team>" to {tmp_path / ".atm-bd" / "phase-bh.toml"}, or set atm.default_team in {tmp_path / ".atm.toml"}'


def test_no_phase_team_and_no_atm_toml_names_both_lines_to_add(tmp_path) -> None:
    _lead_only_phase(tmp_path)
    result = load_config(tmp_path, "bh")
    assert isinstance(result, Err) and isinstance(result.error, ConfigInvalid)
    assert result.error.key == "team" and result.error.fix == _no_team_fix(tmp_path)


def test_the_phase_team_wins_without_any_atm_toml(tmp_path) -> None:
    _lead_only_phase(tmp_path)
    (tmp_path / ".atm-bd" / "phase-bh.toml").write_text('lead = "fenix"\nteam = "sc-compose"\n')
    caller = phase_caller(tmp_path, "bh")
    assert caller == Ok(Caller("sc-compose", "fenix"))


def test_malformed_atm_toml_is_config_invalid_naming_the_file(tmp_path) -> None:
    _lead_only_phase(tmp_path)
    (tmp_path / ".atm.toml").write_text("[atm\ndefault_team = ")
    result = load_config(tmp_path, "bh")
    assert isinstance(result, Err) and isinstance(result.error, ConfigInvalid)
    assert result.error.key == str(tmp_path / ".atm.toml") and result.error.value
    assert "correct the repository .atm.toml syntax" in result.error.fix


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("[other]\nx = 1\n", "None"),
        ('[atm]\ndefault_team = ""\n', "''"),
        ("[atm]\ndefault_team = 7\n", "7"),
    ],
    ids=["absent", "empty", "non-string"],
)
def test_absent_empty_or_non_string_default_team_is_config_invalid(tmp_path, text, value) -> None:
    _lead_only_phase(tmp_path)
    (tmp_path / ".atm.toml").write_text(text)
    result = load_config(tmp_path, "bh")
    assert isinstance(result, Err) and isinstance(result.error, ConfigInvalid)
    assert result.error.key == "team" and result.error.value == value
    assert result.error.fix == _no_team_fix(tmp_path)


def test_stack_membership_config_is_parsed_and_validated(tmp_path) -> None:
    """[console.stack] is the only place a stack id is configured: no code default, no hardcoded phase ids."""
    _team_config(tmp_path)
    path = tmp_path / ".atm-bd" / "console.toml"
    path.parent.mkdir(exist_ok=True)
    path.write_text("[console.stack]\ntrunk = 'integrate/phase-bh'\nnumber = 2180\nrepo = 'randlee/atm-core'\n")

    loaded = load_config(tmp_path, "bh")

    assert isinstance(loaded, Ok)
    assert (loaded.value.stack_trunk, loaded.value.stack_number, loaded.value.stack_repo) == (
        "integrate/phase-bh", 2180, "randlee/atm-core")

    for body, key in (
        ("[console.stack]\nnumber = 2180\n", "console.stack.trunk"),
        ("[console.stack]\ntrunk = 'x'\nnumber = 0\n", "console.stack.number"),
        ("[console.stack]\ntrunk = 'x'\nnumber = 2180\nrepo = 'bad'\n", "console.stack.repo"),
    ):
        path.write_text(body)
        invalid = load_config(tmp_path, "bh")
        assert isinstance(invalid, Err) and isinstance(invalid.error, ConfigInvalid), body
        assert invalid.error.key == key


def test_stack_membership_defaults_to_unconfigured(tmp_path) -> None:
    _team_config(tmp_path)
    loaded = load_config(tmp_path, "bh")
    assert isinstance(loaded, Ok)
    assert (loaded.value.stack_trunk, loaded.value.stack_number, loaded.value.stack_repo) == ("", None, "")


AZURE_ORIGINS = (
    "https://dev.azure.com/RadiantDev/RadiantSource/_git/HitlCore",
    "https://RadiantDev@dev.azure.com/RadiantDev/RadiantSource/_git/HitlCore",
    "git@ssh.dev.azure.com:v3/RadiantDev/RadiantSource/HitlCore",
    "https://radiantdev.visualstudio.com/RadiantSource/_git/HitlCore",
)


def _origin(root: Path, url: str) -> None:
    subprocess.run(("git", "-C", str(root), "remote", "set-url", "origin", url), check=True)


@pytest.mark.parametrize("origin", AZURE_ORIGINS)
def test_github_off_loads_a_non_github_origin_with_no_github_identity(tmp_path, origin) -> None:
    """#512: with github off nothing reads GitHub, so an Azure DevOps origin loads; the identity is empty."""
    _team_config(tmp_path)
    _origin(tmp_path, origin)
    flag = load_config(tmp_path, "bh", github="off")
    assert isinstance(flag, Ok)
    assert (flag.value.github, flag.value.code_root, flag.value.github_repo) == ("off", str(tmp_path), "")
    (tmp_path / ".atm-bd" / "console.toml").write_text("[console]\ngithub = 'off'\n")
    configured = load_config(tmp_path, "bh")
    assert configured == flag


@pytest.mark.parametrize("github", ["graphql", "rest"])
def test_github_reads_still_refuse_a_non_github_origin_and_name_github_off(tmp_path, github) -> None:
    _team_config(tmp_path)
    _origin(tmp_path, AZURE_ORIGINS[1])
    result = load_config(tmp_path, "bh", github=github)
    assert isinstance(result, Err) and isinstance(result.error, ConfigInvalid)
    assert result.error.key == "code_checkout.origin" and result.error.value == repr(AZURE_ORIGINS[1])
    assert "GitHub repository URL" in result.error.fix and "--github off" in result.error.fix


def test_github_off_keeps_a_github_origin_identity(tmp_path) -> None:
    _team_config(tmp_path)
    loaded = load_config(tmp_path, "bh", github="off")
    assert isinstance(loaded, Ok) and loaded.value.github_repo == "example/repo"


def _profile_phase(root: Path, extra: str = "") -> Path:
    """The phase file as the profile installer leaves it: an absolute profile_path, repo, no plan or templates."""
    path = root / ".atm-bd" / "phase-zz.toml"
    path.write_text(f'profile_path = "{root / "install/profile/profile.toml"}"\n'
                    'repo = "RadiantDev/RadiantSource/HitlCore"\nprofile = "lite"\nlead = "lite-lead"\n'
                    f'root = "hitl-phase-zz"\n{extra}')
    return path


def test_profile_phase_loads_without_plan_or_templates_on_an_azure_origin(tmp_path) -> None:
    _team_config(tmp_path)
    _origin(tmp_path, AZURE_ORIGINS[1])
    _profile_phase(tmp_path)
    loaded = load_config(tmp_path, "zz", github="off")
    assert isinstance(loaded, Ok)
    assert (loaded.value.lead, loaded.value.team, loaded.value.code_root, loaded.value.github_repo) == (
        "lite-lead", "atm-dev", str(tmp_path), "")


def test_profile_phase_code_checkout_keeps_the_phase_file_rule(tmp_path) -> None:
    _team_config(tmp_path)
    _profile_phase(tmp_path, 'code_checkout = "/absolute/checkout"\n')
    result = load_config(tmp_path, "zz", github="off")
    assert isinstance(result, Err) and isinstance(result.error, ConfigInvalid)
    assert result.error.key == "code_checkout" and "repository-relative" in result.error.fix


def test_phase_without_a_profile_still_needs_its_templates(tmp_path) -> None:
    _team_config(tmp_path)
    path = tmp_path / ".atm-bd" / "phase-bh.toml"
    path.write_text(path.read_text().split("[templates]")[0])
    result = load_config(tmp_path, "bh", github="off")
    assert isinstance(result, Err) and isinstance(result.error, ConfigInvalid)
    assert result.error.key == "templates.dev"
