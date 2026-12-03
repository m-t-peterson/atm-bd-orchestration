"""Controlled tests for profile-driven registration and the cron wire."""
import json
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from atm_bd_core import OutcomeKind, cron_entry
from atm_bd_core.install import __main__ as installer
from atm_bd_core.install import sync
from atm_bd_core.profile import LoadedProfile, load_profile
from atm_bd_types import ErrorId, Profile, Refusal, Status

ROOT = Path(__file__).resolve().parents[5]
PROFILE = ROOT / "plugins/atm-bd-orchestration/core/tests/fixtures/lite-profile/profile.toml"


GITHUB_ORIGIN = "https://github.com/owner/repo.git"


def origin_argv(primary):
    return ["git", "-C", str(primary), "remote", "get-url", "origin"]


def list_response(argv, calls, tmp_path):
    """Produce the bare-array shape returned by ATM's hook/cron list commands, and a GitHub origin."""
    target = tmp_path / ".atm-bd/install/sample"
    phase = "sample"
    if argv == origin_argv(tmp_path):
        return SimpleNamespace(stdout=GITHUB_ORIGIN + "\n")
    if argv[:3] == ["atm", "hook", "list"]:
        rows = [{"team": "test-team", "phase": phase, "hook": hook,
                 "module_path": str(target / f"{hook}.py"), "cwd": str(tmp_path),
                 "timeout_ms": 2500, "custom": {}, "active": True,
                 "registered_by": "lead", "registered_at": "2026-10-19T00:00:00Z", "disabled_at": None}
                for hook in ("task.assign", "task.start", "task.close")]
        return SimpleNamespace(stdout=json.dumps(rows))
    if argv[:3] == ["atm", "cron", "list"]:
        row = {"id": 1, "generation": 1, "team": "test-team", "phase": phase, "name": "profile",
               "cron_expr": "0 * * * * *", "module_path": str(target / "cron.py"), "cwd": str(tmp_path),
               "args": [str(target / "profile/profile.toml"), str(tmp_path)], "timeout_ms": 30000,
               "jitter_s": 0, "custom": {}, "stop": {"kind": "hook"}, "active": True,
               "created_by": "lead", "created_at": "2026-10-19T00:00:00Z",
               "last_run_at": None, "last_outcome": None, "ended_at": None}
        return SimpleNamespace(stdout=json.dumps([row]))
    return SimpleNamespace(stdout="")


def test_registers_each_declared_hook_and_cron_with_runtime_launchers(tmp_path, monkeypatch):
    calls = []
    phase_dir = tmp_path / ".atm-bd"
    phase_dir.mkdir()
    (phase_dir / "phase-sample.toml").write_text('profile = "lite"\n[templates]\n', encoding="utf-8")
    unrelated = '[atm]\ndefault_team = "other"\n\n[startup.unrelated]\nall = ["leave me alone"]\n'
    (tmp_path / ".atm.toml").write_text(unrelated, encoding="utf-8")
    def run(argv, **kwargs):
        calls.append(argv)
        return list_response(argv, calls, tmp_path)

    monkeypatch.setattr(installer.subprocess, "run", run)
    installer.install(PROFILE, tmp_path, "sample", ROOT, "0 * * * * *", "owner/repo")
    startup = (tmp_path / ".atm.toml").read_text(encoding="utf-8")
    assert startup.startswith(unrelated)
    installer.set_startup(tmp_path, load_profile(PROFILE))
    assert (tmp_path / ".atm.toml").read_text(encoding="utf-8") == startup
    entries = tomllib.loads(startup)["startup"]
    assert entries["unrelated"] == {"all": ["leave me alone"]}
    params = tomllib.loads((PROFILE.parent / "policy.toml").read_text(encoding="utf-8"))["params"]
    for agent, role in ((params["dev_agent"], "dev"), (params["qa_agent"], "qa"), (params["lead"], "lead")):
        [line] = entries[agent]["all"]
        assert line == (f"Your role is {role} in the lite profile. Work only from the assigned template; "
                        "do not load the full orchestration skill. Use atm task start and atm task close as the only "
                        "task transitions. Never write your own task bead. Run no cache commands; hooks refresh their reads.")
    config = tomllib.loads((phase_dir / "phase-sample.toml").read_text(encoding="utf-8"))
    assert config["repo"] == "owner/repo"
    path = Path(config["profile_path"])
    assert path.is_absolute() and path.is_file() and path == path.resolve()
    assert "templates" not in config
    registrations = [args for args in calls if args[:3] == ["atm", "hook", "register"]]
    sync_index = next(i for i, args in enumerate(calls) if args[1:3] == ["-m", "atm_bd_core.install.sync"])
    assert sync_index < calls.index(registrations[0])
    assert [args[3] for args in registrations] == ["task.assign", "task.start", "task.close"]
    for args in registrations:
        entry = Path(args[args.index("--module") + 1])
        assert installer.timeout(entry, "TIMEOUT_MS") == 2500
        assert "os.execv" in entry.read_text(encoding="utf-8")
    [cron] = [args for args in calls if args[:3] == ["atm", "cron", "start"]]
    assert "--until-hook" in cron and cron.count("--arg") == 2
    entry = Path(cron[cron.index("--module") + 1])
    assert installer.timeout(entry, "CRON_TIMEOUT_MS") == 30000



def test_install_resolves_actual_packages_with_uv_dry_run(tmp_path, monkeypatch):
    # A local wheel supplies the unrelated cache dependency, keeping the real resolver offline.
    wheel = tmp_path / "bd_cache_rs-0.1.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("bd_cache_rs-0.1.0.dist-info/METADATA",
                         "Metadata-Version: 2.1\nName: bd-cache-rs\nVersion: 0.1.0\n")
        archive.writestr("bd_cache_rs-0.1.0.dist-info/WHEEL",
                         "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        archive.writestr("bd_cache_rs-0.1.0.dist-info/RECORD", "")
    phase_dir = tmp_path / ".atm-bd"
    phase_dir.mkdir()
    (phase_dir / "phase-sample.toml").write_text('profile = "lite"\n', encoding="utf-8")
    real_run = subprocess.run
    resolved = []

    def run(argv, **kwargs):
        if argv[:3] == ["uv", "pip", "install"]:
            assert argv[5:7] == [str(ROOT / "crates/atm-bd-types"), str(ROOT / "plugins/atm-bd-orchestration/core")]
            assert argv[7] == installer.cache_requirement(ROOT / "plugins/atm-bd-orchestration/core")
            result = real_run(["uv", "pip", "install", "--dry-run", "--offline", "--no-sources",
                               "--python", sys.executable,
                               *argv[5:7], str(wheel)], capture_output=True, text=True, check=True)
            resolved.append(result)
            return result
        return list_response(argv, [], tmp_path)

    monkeypatch.setattr(installer.subprocess, "run", run)
    installer.install(PROFILE, tmp_path, "sample", ROOT, "0 * * * * *", "owner/repo")
    assert len(resolved) == 1


def test_failed_cache_initialization_does_not_register_hooks(tmp_path, monkeypatch):
    calls = []
    phase_dir = tmp_path / ".atm-bd"
    phase_dir.mkdir()
    (phase_dir / "phase-sample.toml").write_text('profile = "lite"\n', encoding="utf-8")

    def run(argv, **kwargs):
        calls.append(argv)
        if argv[1:3] == ["-m", "atm_bd_core.install.sync"]:
            raise subprocess.CalledProcessError(1, argv)
        return list_response(argv, calls, tmp_path)

    monkeypatch.setattr(installer.subprocess, "run", run)
    with pytest.raises(subprocess.CalledProcessError):
        installer.install(PROFILE, tmp_path, "sample", ROOT, "0 * * * * *", "owner/repo")
    assert not any(args[0] == "atm" for args in calls)


def test_cache_sync_must_be_current_and_closes_on_failure(monkeypatch):
    closed = []
    cache = SimpleNamespace(sync=lambda phase, timeout: {"model_current": False}, close=lambda: closed.append(True))
    monkeypatch.setattr(sync.cache_module, "Cache", lambda *args, **kwargs: cache)
    monkeypatch.setattr(sync.shutil, "which", lambda name: "/bin/bd")
    monkeypatch.setattr(sys, "argv", ["sync", "/repo", "phase"])
    with pytest.raises(SystemExit, match="sync incomplete"):
        sync.main()
    assert closed == [True]


def test_launcher_forwards_stdin_stdout_and_exit(tmp_path):
    child = tmp_path / "child.py"
    child.write_text('import sys\nprint(sys.stdin.read(), end="")\nsys.exit(7)\n', encoding="utf-8")
    entry = tmp_path / "entry.py"
    installer.launcher(entry, Path(sys.executable), child, 2500)
    result = subprocess.run([sys.executable, str(entry)], input="payload", text=True, capture_output=True, check=False)
    assert result.stdout == "payload" and result.returncode == 7


def test_invalid_phase_is_rejected_before_side_effects(tmp_path, monkeypatch):
    monkeypatch.setattr(installer.subprocess, "run", lambda *args, **kwargs: pytest.fail("unexpected command"))
    with pytest.raises(ValueError, match="path component"):
        installer.install(PROFILE, tmp_path, "../other", ROOT, "0 * * * * *", "owner/repo")


def test_missing_repo_flag_refuses(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["installer", "profile.toml", "/repo", "bo", "--checkout", "/checkout"])
    with pytest.raises(SystemExit):
        installer.main()
    assert "--repo" in capsys.readouterr().err


AZURE_ORIGINS = (
    "https://dev.azure.com/RadiantDev/RadiantSource/_git/HitlCore",
    "https://RadiantDev@dev.azure.com/RadiantDev/RadiantSource/_git/HitlCore",
    "git@ssh.dev.azure.com:v3/RadiantDev/RadiantSource/HitlCore",
    "https://radiantdev.visualstudio.com/RadiantSource/_git/HitlCore",
)
GITHUB_ORIGINS = (GITHUB_ORIGIN, "git@github.com:owner/repo.git", "ssh://git@github.com/owner/repo.git")
PHASE_TEXT = 'profile = "lite"\nlead = "lead"\n'


def _repo_phase(tmp_path, text=PHASE_TEXT):
    phase_dir = tmp_path / ".atm-bd"
    phase_dir.mkdir()
    path = phase_dir / "phase-sample.toml"
    path.write_text(text, encoding="utf-8")
    return path


def _origin(monkeypatch, tmp_path, origin, calls=None):
    def run(argv, **kwargs):
        assert argv == origin_argv(tmp_path) and kwargs == {"check": True, "capture_output": True, "text": True}
        if calls is not None:
            calls.append(argv)
        if isinstance(origin, BaseException):
            raise origin
        return SimpleNamespace(stdout=origin + "\n")
    monkeypatch.setattr(installer.subprocess, "run", run)


@pytest.mark.parametrize(("origins", "repo"), [
    (GITHUB_ORIGINS, "owner/repo"), (GITHUB_ORIGINS, "Some.Org_1/repo-name.js"),
    (AZURE_ORIGINS, "RadiantDev/RadiantSource/HitlCore"), (AZURE_ORIGINS, "org-1/Project.Name/repo_2"),
    (AZURE_ORIGINS, "org/My Project/repo"), (AZURE_ORIGINS, "org/My  Project/repo"),
])
def test_repo_is_accepted_in_the_origin_providers_form(tmp_path, monkeypatch, origins, repo):
    """#512: --repo is owner/name on GitHub and organization/project/repository on Azure DevOps."""
    path = _repo_phase(tmp_path)
    for origin in origins:
        _origin(monkeypatch, tmp_path, origin)
        installer.set_repo(tmp_path, "sample", repo)
        assert tomllib.loads(path.read_text(encoding="utf-8")) == {"repo": repo, "profile": "lite", "lead": "lead"}


@pytest.mark.parametrize(("origins", "provider", "repo"), [
    (GITHUB_ORIGINS, "gh", "RadiantDev/RadiantSource/HitlCore"), (GITHUB_ORIGINS, "gh", "owner"),
    (GITHUB_ORIGINS, "gh", "owner/"), (GITHUB_ORIGINS, "gh", "owner/re po"), (GITHUB_ORIGINS, "gh", ""),
    (AZURE_ORIGINS, "az", "RadiantSource/HitlCore"), (AZURE_ORIGINS, "az", "org/project/_git/repo"),
    (AZURE_ORIGINS, "az", "org//repo"), (AZURE_ORIGINS, "az", "org/ My Project/repo"),
    (AZURE_ORIGINS, "az", "org/My%20Project/repo"), (AZURE_ORIGINS, "az", "org/My Project/repo "),
    (AZURE_ORIGINS, "az", "https://dev.azure.com/org/project/_git/repo"),
])
def test_repo_in_another_form_is_refused_before_the_phase_file_changes(tmp_path, monkeypatch, origins, provider,
                                                                      repo):
    path = _repo_phase(tmp_path)
    form = {"gh": "owner/name", "az": "organization/project/repository"}[provider]
    for origin in origins:
        _origin(monkeypatch, tmp_path, origin)
        with pytest.raises(ValueError, match=f"--repo must be {form} for the {provider} provider"):
            installer.set_repo(tmp_path, "sample", repo)
        assert path.read_text(encoding="utf-8") == PHASE_TEXT


@pytest.mark.parametrize(("provider", "repo", "other"), [
    ("az", "RadiantDev/RadiantSource/HitlCore", GITHUB_ORIGIN), ("gh", "owner/repo", AZURE_ORIGINS[0]),
])
def test_phase_provider_key_selects_the_form_without_reading_origin(tmp_path, monkeypatch, provider, repo, other):
    """The phase file's provider wins over the origin, as in the tick (resolve_provider)."""
    path = _repo_phase(tmp_path, f'provider = "{provider}"\n' + PHASE_TEXT)
    monkeypatch.setattr(installer.subprocess, "run", lambda *args, **kwargs: pytest.fail("origin must not be read"))
    installer.set_repo(tmp_path, "sample", repo)
    assert tomllib.loads(path.read_text(encoding="utf-8"))["repo"] == repo
    wrong = "owner/repo" if provider == "az" else repo + "/extra"
    with pytest.raises(ValueError, match=f"for the {provider} provider"):
        installer.set_repo(tmp_path, "sample", wrong)


@pytest.mark.parametrize(("phase_text", "origin", "message"), [
    ('provider = "gitlab"\n' + PHASE_TEXT, None, "unknown provider 'gitlab'"),
    (PHASE_TEXT, "https://gitlab.example/group/project.git", "matches no provider; set provider in"),
    (PHASE_TEXT, subprocess.CalledProcessError(2, ["git"]), "cannot read the origin of .*set provider in"),
])
def test_unresolvable_provider_is_refused_with_the_fix(tmp_path, monkeypatch, phase_text, origin, message):
    path = _repo_phase(tmp_path, phase_text)
    if origin is None:
        monkeypatch.setattr(installer.subprocess, "run", lambda *args, **kwargs: pytest.fail("origin must not be read"))
    else:
        _origin(monkeypatch, tmp_path, origin)
    with pytest.raises(ValueError, match=message):
        installer.set_repo(tmp_path, "sample", "owner/repo")
    assert path.read_text(encoding="utf-8") == phase_text


def test_azure_install_records_the_three_part_repo(tmp_path, monkeypatch):
    path = _repo_phase(tmp_path)
    def run(argv, **kwargs):
        if argv == origin_argv(tmp_path):
            return SimpleNamespace(stdout=AZURE_ORIGINS[1] + "\n")
        return list_response(argv, [], tmp_path)
    monkeypatch.setattr(installer.subprocess, "run", run)
    installer.install(PROFILE, tmp_path, "sample", ROOT, "0 * * * * *", "RadiantDev/RadiantSource/HitlCore")
    assert tomllib.loads(path.read_text(encoding="utf-8"))["repo"] == "RadiantDev/RadiantSource/HitlCore"


def test_cron_tick_passes_profile_phase_and_primary(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(cron_entry, "tick", lambda *args: seen.append(args) or SimpleNamespace(outcomes=[]))
    envelope = {"hook": "cron.tick", "phase": "bo", "request": {"created_by": "lead", "args": ["/profile", str(tmp_path)]}}
    assert cron_entry.handle(envelope) == {"result": "pass-through"}
    assert seen == [(Path("/profile"), "bo", tmp_path)]
    monkeypatch.setattr(cron_entry, "tick", lambda *args: Refusal(ErrorId.PROFILE_MISMATCH, error="bad"))
    assert cron_entry.handle(envelope)["result"] == "refused"
    failed = SimpleNamespace(kind=OutcomeKind.FAILED, failure=Refusal(ErrorId.REQUEST_INVALID, reason="as rejected"))
    sent = SimpleNamespace(kind=OutcomeKind.SENT, failure=None)
    monkeypatch.setattr(cron_entry, "tick", lambda *args: SimpleNamespace(outcomes=[sent, failed]))
    reply = cron_entry.handle(envelope)
    assert reply["result"] == "refused" and "as rejected" in reply["message"]


def test_cron_stop_only_when_root_bead_is_closed(monkeypatch, tmp_path):
    """ADR-069 D4 pins the atm-bd schedule stop condition to phase-root closure."""
    monkeypatch.setattr(cron_entry, "load_profile", lambda path: SimpleNamespace(profile=SimpleNamespace(name="x")))
    monkeypatch.setattr(cron_entry, "PhaseFilesCli", lambda: SimpleNamespace(
        load=lambda *args: SimpleNamespace(key=lambda name: "root")))
    monkeypatch.setattr(cron_entry.CacheStore, "for_phase", lambda phase: SimpleNamespace(
        show=lambda root: SimpleNamespace(status=Status.CLOSED)))
    request = {"hook": "cron.stop", "phase": "bo", "request": {"created_by": "lead", "args": ["/profile", str(tmp_path)]}}
    assert cron_entry.handle(request) == {"stop": True, "reason": "phase closed"}
    monkeypatch.setattr(cron_entry.CacheStore, "for_phase", lambda phase: SimpleNamespace(
        show=lambda root: SimpleNamespace(status=Status.OPEN)))
    assert cron_entry.handle(request) == {"stop": False}


def test_reinstall_reuses_venv_and_identical_active_hooks_and_cron(tmp_path, monkeypatch):
    phase_dir = tmp_path / ".atm-bd"
    phase_dir.mkdir()
    (phase_dir / "phase-sample.toml").write_text('profile = "lite"\n', encoding="utf-8")
    python = phase_dir / "install/sample/venv/bin/python"
    python.parent.mkdir(parents=True)
    python.touch()
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        if argv[:3] in (["atm", "hook", "register"], ["atm", "cron", "start"]):
            raise subprocess.CalledProcessError(3, argv)
        return list_response(argv, calls, tmp_path)

    monkeypatch.setattr(installer.subprocess, "run", run)
    installer.install(PROFILE, tmp_path, "sample", ROOT, "0 * * * * *", "owner/repo")
    assert not any(args[:2] == ["uv", "venv"] for args in calls)
    assert any(args[:3] == ["atm", "cron", "list"] for args in calls)


def test_cache_requirement_uses_core_project_source(tmp_path):
    revision = "a" * 40
    (tmp_path / "pyproject.toml").write_text(
        f'[tool.uv.sources]\nbd-cache-rs = {{ git = "https://example.test/cache", rev = "{revision}", '
        'subdirectory = "python/cache" }\n', encoding="utf-8")
    assert installer.cache_requirement(tmp_path) == (
        f"bd-cache-rs @ git+https://example.test/cache@{revision}#subdirectory=python/cache")


def test_startup_uses_arbitrary_declared_policy_parameters(tmp_path):
    policy = tmp_path / "policy.toml"
    policy.write_text('[params]\nworker_name = "worker"\nworker_message = "instructions"\n', encoding="utf-8")
    loaded = LoadedProfile(Profile("test", ["stage"], {}, {}, "policy.toml",
                                   startup={"worker_name": "worker_message"}), tmp_path)
    installer.set_startup(tmp_path, loaded)
    assert tomllib.loads((tmp_path / ".atm.toml").read_text(encoding="utf-8"))["startup"] == {
        "worker": {"all": ["instructions"]}}


def test_phase_paths_remove_template_tables_and_preserve_unrelated_tables(tmp_path):
    phase_dir = tmp_path / ".atm-bd"
    phase_dir.mkdir()
    path = phase_dir / "phase-sample.toml"
    path.write_text('[templates]\nold = "obsolete"\n  [templates.sub]\nkeep = "yes"\n'
                    '[unrelated]\nvalue = 7\n', encoding="utf-8")
    installer.set_phase_paths(tmp_path, "sample", PROFILE)
    result = tomllib.loads(path.read_text(encoding="utf-8"))
    assert "templates" not in result
    assert result["profile_path"] == str(PROFILE.resolve())
    assert result["unrelated"] == {"value": 7}


def test_rewrite_rejects_invalid_input_and_output_without_modifying_original(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('valid = "before"\n', encoding="utf-8")
    with pytest.raises(tomllib.TOMLDecodeError):
        installer._rewrite(path, lambda source: "invalid = [")
    assert path.read_text(encoding="utf-8") == 'valid = "before"\n'
    assert not path.with_suffix(".toml.tmp").exists()
    path.write_text("invalid = [", encoding="utf-8")
    with pytest.raises(tomllib.TOMLDecodeError):
        installer._rewrite(path, lambda source: pytest.fail("invalid input must not be transformed"))
    assert path.read_text(encoding="utf-8") == "invalid = ["


def test_startup_preserves_indented_nested_table(tmp_path):
    policy = tmp_path / "policy.toml"
    policy.write_text('[params]\nname = "worker"\nmessage = "new"\n', encoding="utf-8")
    path = tmp_path / ".atm.toml"
    path.write_text('[startup.worker]\nall = ["old"]\n  [startup.worker.extra]\nkeep = true\n',
                    encoding="utf-8")
    loaded = LoadedProfile(Profile("test", ["stage"], {}, {}, "policy.toml",
                                   startup={"name": "message"}), tmp_path)
    installer.set_startup(tmp_path, loaded)
    assert tomllib.loads(path.read_text(encoding="utf-8"))["startup"]["worker"] == {
        "all": ["new"], "extra": {"keep": True}}


def test_empty_final_templates_header_is_removed(tmp_path):
    phase_dir = tmp_path / ".atm-bd"
    phase_dir.mkdir()
    path = phase_dir / "phase-sample.toml"
    path.write_text("[templates]", encoding="utf-8")
    installer.set_phase_paths(tmp_path, "sample", PROFILE)
    assert "templates" not in tomllib.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("name, source, expected", [
    ("TIMEOUT_MS", "TIMEOUT_MS = 1234\n", 1234),
    ("CRON_TIMEOUT_MS", "CRON_TIMEOUT_MS = 30000\n", 30000),
])
def test_timeout_reads_literal_without_executing_module(tmp_path, name, source, expected):
    module = tmp_path / "hook.py"
    module.write_text(source + "raise RuntimeError('must not execute')\n", encoding="utf-8")
    assert installer.timeout(module, name) == expected


@pytest.mark.parametrize("source", ["", "TIMEOUT_MS = 0\n", "TIMEOUT_MS = -1\n",
                                    "TIMEOUT_MS = True\n", "TIMEOUT_MS: int = 50\n",
                                    "TIMEOUT_MS = int('50')\n"])
def test_timeout_rejects_missing_or_invalid_declarations(tmp_path, source):
    module = tmp_path / "hook.py"
    module.write_text(source, encoding="utf-8")
    with pytest.raises(ValueError):
        installer.timeout(module, "TIMEOUT_MS")


@pytest.mark.parametrize("kind,mutation", [
    ("hook", "missing"), ("hook", "inactive"), ("hook", "wrong_module"), ("hook", "wrong_phase"),
    ("cron", "missing"), ("cron", "inactive"), ("cron", "wrong_module"), ("cron", "wrong_phase"),
    ("cron", "wrong_args"), ("cron", "wrong_stop"),
])
def test_registration_check_refuses_missing_or_wrong_rows(tmp_path, monkeypatch, kind, mutation):
    hooks = {name: tmp_path / f".atm-bd/install/sample/{name}.py"
             for name in ("task.assign", "task.start", "task.close")}
    target = tmp_path / ".atm-bd/install/sample"
    entry = target / "cron.py"
    cron_args = [str(target / "profile/profile.toml"), str(tmp_path)]

    def run(argv, **kwargs):
        response = list_response(argv, [], tmp_path)
        if argv[1] == kind:
            rows = json.loads(response.stdout)
            if mutation == "missing":
                rows.pop()
            else:
                row = rows[-1]
                if mutation == "inactive":
                    row["active"] = False
                elif mutation == "wrong_module":
                    row["module_path"] = "/other.py"
                elif mutation == "wrong_phase":
                    row["phase"] = "other"
                elif mutation == "wrong_args":
                    row["args"] = []
                else:
                    row["stop"] = {"kind": "manual"}
            return SimpleNamespace(stdout=json.dumps(rows))
        return response

    monkeypatch.setattr(installer.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="active"):
        installer.verify_registrations("sample", tmp_path, hooks, entry, "0 * * * * *", cron_args)


def test_registration_list_rejects_non_array(tmp_path, monkeypatch):
    monkeypatch.setattr(installer.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(stdout='{"rows": []}'))
    with pytest.raises(ValueError, match="JSON array"):
        installer.list_registrations("hook", "sample")


def test_install_fails_when_registered_hook_is_absent(tmp_path, monkeypatch):
    phase_dir = tmp_path / ".atm-bd"
    phase_dir.mkdir()
    (phase_dir / "phase-sample.toml").write_text('profile = "lite"\n', encoding="utf-8")
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        response = list_response(argv, calls, tmp_path)
        if argv[:3] == ["atm", "hook", "list"]:
            rows = json.loads(response.stdout)
            rows.pop()
            return SimpleNamespace(stdout=json.dumps(rows))
        return response

    monkeypatch.setattr(installer.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="active hook task.close"):
        installer.install(PROFILE, tmp_path, "sample", ROOT, "0 * * * * *", "owner/repo")
    assert any(argv[:3] == ["atm", "cron", "start"] for argv in calls)
    assert any(argv[:3] == ["atm", "hook", "list"] for argv in calls)
    assert any(argv[:3] == ["atm", "cron", "list"] for argv in calls)


@pytest.mark.parametrize("mismatch", ["missing", "inactive", "phase", "hook", "module_path", "cwd", "timeout_ms", "custom"])
def test_reinstall_does_not_mask_nonmatching_hook_registration(tmp_path, monkeypatch, mismatch):
    phase_dir = tmp_path / ".atm-bd"
    phase_dir.mkdir()
    (phase_dir / "phase-sample.toml").write_text('profile = "lite"\n', encoding="utf-8")
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        if argv[:3] == ["atm", "hook", "register"]:
            raise subprocess.CalledProcessError(3, argv)
        response = list_response(argv, calls, tmp_path)
        if argv[:3] == ["atm", "hook", "list"]:
            rows = json.loads(response.stdout)
            if mismatch == "missing":
                rows.pop(0)
            elif mismatch == "inactive":
                rows[0]["active"] = False
            else:
                rows[0][mismatch] = (1 if mismatch == "timeout_ms" else {"unexpected": True} if mismatch == "custom" else "other")
            return SimpleNamespace(stdout=json.dumps(rows))
        return response

    monkeypatch.setattr(installer.subprocess, "run", run)
    with pytest.raises(subprocess.CalledProcessError):
        installer.install(PROFILE, tmp_path, "sample", ROOT, "0 * * * * *", "owner/repo")
    assert not any(argv[:3] == ["atm", "cron", "start"] for argv in calls)
