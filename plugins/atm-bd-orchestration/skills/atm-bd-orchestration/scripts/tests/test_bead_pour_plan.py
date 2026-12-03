"""Fixed-input tests of bead-groups' requests, plans and receipt handling.

The external attach engine owns graph mutation and idempotency. PourPlanTests
check its caller's contract with fixed inputs and no process; RealAttachTests
run the real sc-compose attach API against a real embedded-bd workspace.
"""
from __future__ import annotations

from contextlib import redirect_stdout
from copy import deepcopy
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from unittest.mock import Mock, patch

SCRIPTS = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("bead_groups_plan", str(SCRIPTS / "bead-groups"))
spec = importlib.util.spec_from_loader(loader.name, loader)
assert spec is not None
groups = importlib.util.module_from_spec(spec)
loader.exec_module(groups)
import sc_render


class PlanFixture:
    def __init__(self, root):
        self.root = root
        self.runner = object.__new__(groups.Run)
        self.runner.repo = root
        self.runner.option = None
        self.runner.config = {"worktree_base": str(root / "worktrees"), "lint_command": "just lint",
                              "policy_path": "policy.md", "max_sanity_rounds": 5,
                              "reviewers_round1": ["req-qa", "arch-qa"]}
        self.runner.plans = {}
        self.runner.sidecars = {}
        self.rows = {}
        self.runner.bd = Mock()
        self.runner.bd.show.side_effect = lambda bead: deepcopy(self.rows.get(bead))

    def sprint(self, phase="x", number=1, predecessors=()):
        name, bead = f"{phase}-{number}", f"t-{phase}-{number}"
        self.rows[bead] = {
            "id": bead, "status": "open", "priority": 2, "title": f"{name}: the work",
            "metadata": {"phase": phase, "sprint": name, "stack": f"phase-{phase}",
                         "layer": number, "difficulty": "normal", "branch": f"sprint/{name}",
                         "worktree": str(self.root / "worktrees" / name),
                         "pr_target": f"integrate/phase-{phase}", "requirements": ["REQ-1"], "adrs": ["NONE"]},
        }
        self.runner.__dict__.setdefault("features", {})[phase] = {"stack_bead": f"t-phase-{phase}.stack",
                                                                  "phase_feature": f"phase-{phase}: feature"}
        self.runner.plans.setdefault(phase, {})[name] = (bead, f"{bead}.group-sanity", list(predecessors))
        self.rows[f"{bead}.group-qa"] = {"id": f"{bead}.group-qa", "status": "open"}
        self.rows[f"t-phase-{phase}.stack"] = {
            "id": f"t-phase-{phase}.stack", "labels": [f"phase-{phase}", "stage:stack"],
            "metadata": {"trunk": f"integrate/phase-{phase}", "stack_number": None, "layers": []},
        }
        return bead

    def findings(self, sprint, qa, *rows, round_=1):
        path = self.root / "findings.json"
        path.write_text(json.dumps({"sprint": sprint, "round": round_, "filed_by": qa,
                                    "found_at_commit": "abc1234", "findings": list(rows)}))
        with patch.object(groups.sprint_index_common, "load_phase_config",
                          return_value={"root": f"t-phase-{self.rows[sprint]['metadata']['phase']}"}):
            return self.runner.finding_targets(path)

    def formula(self, target):
        """Render formula data in-process, normalizing the attach engine's pass delimiters."""
        source = groups.bead_formulas.template(target["formula"], self.root).read_text()
        template = self.root / "formula-pass.toml.j2"
        template.write_text(source.replace("{{{", "{{").replace("}}}", "}}"))
        return tomllib.loads(sc_render.render(template, target["compose"]))



def assert_close_fields(case, steps, parent, ref, work):
    """Every poured step carries close_fields.POURED for its role, naming its group's own beads."""
    import close_fields
    for step in steps:
        metadata = step["metadata"]
        case.assertEqual([k for k in close_fields.POURED if metadata.get(k) in (None, "")], [], step["id"])
        case.assertEqual(metadata["role"], {"sanity": "sanity"}.get(step["id"], step["id"]))
        case.assertEqual((metadata["checked_bead"], metadata["sanity_bead"], metadata["qa_bead"], metadata["base"]),
                         (f"{parent}.{ref}-{work}", f"{parent}.{ref}-sanity", f"{parent}.{ref}-qa", metadata["pr_target"]))
        case.assertEqual((metadata["stack_bead"], metadata["lint_command"], metadata["max_sanity_rounds"]),
                         ("t-phase-x.stack", "just lint", 5))


class PourPlanTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.fixture = PlanFixture(Path(temporary.name))
        self.runner = self.fixture.runner
        self.sprint = self.fixture.sprint()
        self.no_process = patch("subprocess.Popen", side_effect=AssertionError("unit test spawned a process"))
        self.no_process.start()
        self.addCleanup(self.no_process.stop)
        self.no_socket = patch("socket.socket", side_effect=AssertionError("unit test opened a socket"))
        self.no_socket.start()
        self.addCleanup(self.no_socket.stop)

    def test_sprint_formula_and_relations_for_every_option(self):
        dependent = self.fixture.sprint(number=2, predecessors=("x-1",))
        for option in "ABC":
            with self.subTest(option=option):
                self.runner.option = option
                target = self.runner.sprint_target(dependent)
                formula = self.fixture.formula(target)
                steps = formula["steps"]
                self.assertEqual([step["id"] for step in steps], ["dev"] if option == "A" else ["dev", "sanity", "qa"])
                assert_close_fields(self, steps, dependent, "group", "dev")
                self.assertEqual(steps[0]["metadata"]["checked_title"], "x-2: the work")
                for step in steps:
                    self.assertNotIn("assignee", step)
                    for key in ("branch", "worktree", "pr_target", "difficulty"):
                        self.assertEqual(step["metadata"][key], self.fixture.rows[dependent]["metadata"][key])
                relations, missing = self.runner.relations(target, preview=False)
                self.assertEqual(missing, [])
                predecessor = f"{self.sprint}.group-{'dev' if option == 'A' else 'sanity'}"
                self.assertIn({"from": "step:dev", "to": f"bead:{predecessor}", "type": "blocks"}, relations)
                if option != "A":
                    self.assertEqual(steps[1].get("needs", []), ["dev"] if option == "C" else [])
                    self.assertEqual(steps[2]["needs"], ["sanity"])
                    self.assertIn({"from": "step:qa", "to": "step:dev", "type": "validates"}, relations)
                    if option == "B":
                        self.assertIn({"from": "step:sanity", "to": "step:dev", "type": "validates"}, relations)

    def test_flat_finding_formula_and_layer_cut(self):
        self.fixture.rows["t-phase-x.stack"]["metadata"]["layers"] = [
            {"branch": "fix/x-previous", "pr": 1, "head": "a" * 40, "base": "b" * 40, "linked": True}]
        finding = {"ref": "qa1-f1", "severity": "blocking", "reviewer": "arch-qa", "title": "issue", "remedy": "fix it"}
        for option in "ABC":
            with self.subTest(option=option):
                self.runner.option = option
                target = self.fixture.findings(self.sprint, f"{self.sprint}.group-qa", finding)[0]
                self.assertEqual(target["compose"]["parent"], self.sprint)
                self.assertEqual(target["compose"]["ref"], "qa1-f1-r1")
                steps = self.fixture.formula(target)["steps"]
                self.assertEqual([step["id"] for step in steps], ["fix"] if option == "A" else ["fix", "sanity", "qa"])
                for step in steps:
                    self.assertEqual(step["metadata"]["pr_target"], "fix/x-previous")
                    self.assertEqual(step["metadata"]["branch"], "fix/x-1-qa1-f1")
                self.assertEqual(steps[0]["metadata"]["requirements"], ["REQ-1"])
                assert_close_fields(self, steps, self.sprint, "qa1-f1-r1", "fix")
                self.assertEqual(steps[0]["metadata"]["checked_title"], steps[0]["title"])  # the fix bead's own title
                relations, _ = self.runner.relations(target, preview=False)
                self.assertIn({"from": "step:fix", "to": f"bead:{self.sprint}.group-qa", "type": "discovered-from"}, relations)

    def test_override_formula_wins_and_missing_variable_is_not_silently_filled(self):
        target = self.runner.sprint_target(self.sprint)
        source = groups.bead_formulas.template("sprint-group", self.fixture.root).read_text()
        override = self.fixture.root / ".atm-bd/formula/sprint-group.formula.toml.j2"
        override.parent.mkdir(parents=True)
        override.write_text(source.replace("Dev work for sprint", "OVERRIDE work for sprint"))
        self.assertTrue(self.fixture.formula(target)["steps"][0]["description"].startswith("OVERRIDE"))
        override.write_text(source.replace("Dev work for sprint", "{{{ extra }}} work for sprint"))
        with self.assertRaisesRegex(sc_render.RenderError, "extra"):
            self.fixture.formula(target)

    def test_schema_read_failure_returns_cannot_run_without_attach(self):
        import bead_schema
        target = self.runner.sprint_target(self.sprint)
        graph = {"ids": {}, "nodes": [], "edges": []}
        with (patch.object(groups, "Run", return_value=self.runner),
              patch.object(groups.repo_config, "repo_root", return_value=self.fixture.root),
              patch.object(self.runner, "pour", return_value={"ids": {}, "nodes": [], "edges": [], "graph": graph}) as pour,
              patch.object(bead_schema, "load_phase", side_effect=ValueError("invalid schema response")),
              redirect_stdout(io.StringIO()) as output):
            code = groups.main(["--json", "--sprint", self.sprint])
        self.assertEqual(code, groups.FAILED)
        self.assertEqual(json.loads(output.getvalue())["error"], {
            "code": "BEAD_GROUPS_CANNOT_RUN", "message": "invalid schema response"})
        pour.assert_called_once_with(target, preview=True)
        self.runner.bd.run.assert_not_called()

    def test_closed_qa_refusal_is_checked_once_before_preview_with_noop_and_validate_exceptions(self):
        import bead_schema
        qa = f"{self.sprint}.group-qa"
        finding = {"ref": "qa1-f1", "severity": "blocking", "reviewer": "arch-qa", "title": "issue", "remedy": "fix"}
        for option in ("A", "C"):
            for closed in (False, True):
                for presence in ("missing", "partial", "existing"):
                    for validate in (False, True):
                        with self.subTest(option=option, closed=closed, presence=presence, validate=validate):
                            self.runner.option = option
                            self.fixture.rows[qa]["status"] = "closed" if closed else "open"
                            for step in ("fix", "sanity", "qa"):
                                self.fixture.rows.pop(f"{self.sprint}.qa1-f1-r1-{step}", None)
                            target = self.fixture.findings(self.sprint, qa, finding)[0]
                            steps = self.runner.steps(target)
                            present = [] if presence == "missing" else steps[:1] if presence == "partial" else steps
                            for step in present:
                                bead = groups.attach_id(self.sprint, target["compose"]["ref"], step)
                                self.fixture.rows[bead] = {"id": bead}
                            modes = []

                            def pour(_target, *, preview):
                                modes.append(preview)
                                return {"ids": {}, "nodes": [], "edges": [], "missing": [],
                                        "graph": {"nodes": [], "edges": []}}

                            with (patch.object(groups, "Run", return_value=self.runner),
                                  patch.object(groups.repo_config, "repo_root", return_value=self.fixture.root),
                                  patch.object(self.runner, "finding_targets", return_value=[target]),
                                  patch.object(self.runner, "pour", side_effect=pour),
                                  patch.object(bead_schema, "load_phase", return_value=[]),
                                  redirect_stdout(io.StringIO()) as output):
                                code = groups.main(["--json", "--findings", "unused.json", *(["--validate"] if validate else [])])
                            refused = closed and not validate and len(present) < len(steps)
                            self.assertEqual(code, groups.FAILED if refused else groups.SUCCESS)
                            self.assertEqual(modes, [] if refused else [True] if validate else [True, False])
                            if refused:
                                error = json.loads(output.getvalue())["targets"][0]["error"]
                                self.assertEqual(error["code"], "BEAD_GROUPS_QA_CLOSED")
                            self.assertFalse(hasattr(self.runner, "validate"))
                            self.runner.bd.run.assert_not_called()

    def test_missing_relation_handling_uses_the_explicit_preview_mode(self):
        dependent = self.fixture.sprint(number=2, predecessors=("x-1",))
        target = self.runner.sprint_target(dependent)
        preview_relations, missing = self.runner.relations(target, preview=True)
        applied_relations, applied_missing = self.runner.relations(target, preview=False)
        relation = {"from": "step:dev", "to": f"bead:{self.sprint}.group-sanity", "type": "blocks"}
        self.assertNotIn(relation, preview_relations)
        self.assertIn(relation, applied_relations)
        self.assertEqual(len(missing), 1)
        self.assertIn(f"missing bead {self.sprint}.group-sanity", missing[0])
        self.assertEqual(applied_missing, [])



def run_bounded(argv: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
    """subprocess.run with a failure-only deadline; a hung command fails with what it printed."""
    try:
        return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False, timeout=120, **kwargs)
    except subprocess.TimeoutExpired as expired:
        raise AssertionError(f"{argv} did not finish in 120s\nstdout: {expired.stdout!r}\nstderr: {expired.stderr!r}") from expired


def bd_workspace(root: Path) -> dict[str, str]:
    """A real beads workspace at `root` on the CI-pinned embedded bd; returns the environment that reaches it."""
    from test_templates import _embedded_git_env
    bin_dir = root / "bin"
    bin_dir.mkdir()
    bd = bin_dir / ("bd.exe" if os.name == "nt" else "bd")
    shutil.copy2(os.environ["ATM_TEST_BD"], bd)
    env = _embedded_git_env(root)
    env.update(HOME=str(root), PATH=str(bin_dir) + os.pathsep + os.environ.get("PATH", ""))
    for argv in (["git", "init", "-q"], [str(bd), "init", "--prefix", "t", "--non-interactive", "--quiet"]):
        result = run_bounded(argv, cwd=root, env=env)
        assert result.returncode == 0, result.stdout + result.stderr
    return env


@unittest.skipUnless(os.environ.get("ATM_TEST_BD"), "the CI-pinned embedded bd (ATM_TEST_BD) is required")
class RealAttachTests(unittest.TestCase):
    """bead-groups against the real sc-compose attach API and a real beads workspace: nothing here is faked."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        self.env = bd_workspace(root)
        environ = patch.dict(os.environ, self.env, clear=True)
        environ.start()
        self.addCleanup(environ.stop)
        self.fixture = PlanFixture(root)
        self.runner = self.fixture.runner
        self.sprint = self.fixture.sprint()
        self.formula_dir = root / ".atm-bd/formula"
        self.formula_dir.mkdir(parents=True)
        for suffix in ("formula.toml.j2", "relations.json"):
            shutil.copy2(SCRIPTS.parent / "formulas" / f"sprint-group.{suffix}", self.formula_dir / f"sprint-group.{suffix}")
        self.import_rows({"id": self.sprint, "title": "x-1: the work", "issue_type": "task"})
        self.ids = {step: f"{self.sprint}.group-{step}" for step in ("dev", "sanity", "qa")}
        self.fixture.rows.pop(self.ids["qa"])  # the attach pours it; the bd stand-in answers only for the container

    def bd(self, *args, expected=0):
        result = run_bounded(["bd", *args], cwd=self.fixture.root, env=self.env)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result

    def import_rows(self, *rows):
        path = self.fixture.root / "rows.jsonl"
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        self.bd("import", str(path))

    def exists(self, bead):
        return run_bounded(["bd", "show", bead, "--json"], cwd=self.fixture.root, env=self.env).returncode == 0

    def request(self, target, preview):
        stem = f"{target['id']}.{target['compose']['ref']}.{target['formula']}"
        return json.loads((self.fixture.root / ".atm-bd/pour" / f"{stem}.request.json").read_text())

    def main(self, *argv):
        with (patch.object(groups, "Run", return_value=self.runner),
              patch.object(groups.repo_config, "repo_root", return_value=self.fixture.root),
              redirect_stdout(io.StringIO()) as output):
            code = groups.main(["--json", *argv])
        return code, json.loads(output.getvalue())

    def test_attach_reports_created_existing_and_interrupted_groups(self):
        target = self.runner.sprint_target(self.sprint)
        for expected in (("created",) * 3, ("existing",) * 3, ("existing", "existing", "created")):
            with self.subTest(actions=expected):
                if expected[-1] == "created" and expected[0] == "existing":
                    self.bd("delete", self.ids["qa"], "--force")
                attachment = self.runner.pour(target, preview=False)
                self.assertEqual(attachment["ids"], self.ids)
                self.assertEqual([(n["id"], n["action"]) for n in attachment["nodes"]], list(zip(self.ids.values(), expected)))
                request = self.request(target, preview=False)
                self.assertEqual((request["parent"], request["ref"], request["operation"], request["pour_authorization"]),
                                 (self.sprint, "group", "attach", "CreatePersistentBeads"))
                self.assertEqual((request["compose_variables"], request["bead_variables"]), (target["compose"], {}))
                self.assertTrue(all(self.exists(bead) for bead in self.ids.values()))
                self.runner.bd.run.assert_not_called()

    def test_preview_writes_nothing_and_request_mode_does_not_leak(self):
        target = self.runner.sprint_target(self.sprint)
        for preview in (True, False, True):
            with self.subTest(preview=preview):
                attachment = self.runner.pour(target, preview=preview)
                request = self.request(target, preview)
                self.assertEqual(request["operation"], "preview_attach" if preview else "attach")
                self.assertEqual("pour_authorization" in request, not preview)
                self.assertEqual({n["action"] for n in attachment["nodes"]}, {"create" if preview else "created"}
                                 if not self.exists(self.ids["dev"]) or not preview else {"existing"})
                self.assertFalse(hasattr(self.runner, "validate"))
        self.assertTrue(self.exists(self.ids["dev"]))

    def test_first_preview_creates_no_bead(self):
        self.runner.pour(self.runner.sprint_target(self.sprint), preview=True)
        self.assertFalse(any(self.exists(bead) for bead in self.ids.values()))

    def test_unsupplied_variable_is_refused_with_template_and_variable(self):
        path = self.formula_dir / "sprint-group.formula.toml.j2"
        path.write_text(path.read_text().replace("Dev work for sprint", "{{{ extra }}} work for sprint"))
        with self.assertRaises(groups.TargetError) as caught:
            self.runner.pour(self.runner.sprint_target(self.sprint), preview=True)
        self.assertEqual(caught.exception.code, "BEADS_RENDER_FAILED")
        self.assertIn("undefined variable: extra", str(caught.exception))
        self.assertIn("sprint-group.formula.toml.j2", str(caught.exception))

    def test_main_checks_the_plan_before_applying_and_creates_only_the_missing_bead(self):
        import bead_schema
        self.runner.pour(self.runner.sprint_target(self.sprint), preview=False)
        self.bd("delete", self.ids["qa"], "--force")
        events, checked = [], []

        def spy(name, call):
            def recorded(request):
                events.append(name)
                return call(request)
            return recorded

        def validate(rows):
            events.append("validate")
            checked.extend(rows)
            return []

        with (patch.object(groups.beads, "preview_attach", spy("preview_attach", groups.beads.preview_attach)),
              patch.object(groups.beads, "attach", spy("attach", groups.beads.attach)),
              patch.object(bead_schema, "load_phase", return_value=[]),
              patch.object(bead_schema, "validate_phase", side_effect=validate)):
            code, report = self.main("--sprint", self.sprint)
        self.assertEqual(code, 0, report)
        self.assertEqual(events, ["preview_attach", "validate", "attach"])
        self.assertEqual([row["id"] for row in checked], [self.ids["qa"]])
        self.assertEqual([(n["id"], n["action"]) for n in report["targets"][0]["nodes"]],
                         [(self.ids["dev"], "existing"), (self.ids["sanity"], "existing"), (self.ids["qa"], "created")])
        self.runner.bd.run.assert_not_called()

    def test_real_schema_rejects_a_rendered_sanity_without_branch_before_any_attach(self):
        path = self.formula_dir / "sprint-group.formula.toml.j2"
        head, sanity = path.read_text().split('id = "sanity"', 1)
        path.write_text(head + 'id = "sanity"' + sanity.replace('branch = "{{{ branch }}}"\n', "", 1))
        import bead_schema
        for mode in ([], ["--validate"]):
            with self.subTest(mode=mode):
                operations = []

                def spy(request, call=groups.beads.preview_attach):
                    operations.append(request.operation)
                    return call(request)

                with (patch.object(groups.beads, "preview_attach", spy),
                      patch.object(groups.beads, "attach", side_effect=AssertionError("attach after a schema problem")),
                      patch.object(bead_schema, "load_phase", return_value=[])):
                    code, report = self.main("--sprint", self.sprint, *mode)
                self.assertEqual(code, groups.PROBLEMS)
                self.assertTrue(report["schema_problems"])
                self.assertTrue(any(problem.startswith(f"{self.ids['sanity']}: branch:")
                                    for problem in report["targets"][0]["problems"]), report)
                self.assertEqual(operations, ["preview_attach"])
                self.assertFalse(any(self.exists(bead) for bead in self.ids.values()))

    def test_prospective_plan_receives_its_dependencies(self):
        attachment = self.runner.pour(self.runner.sprint_target(self.sprint), preview=True)
        prospective = {node["id"]: node for node in self.runner.prospective(attachment)}
        self.assertEqual(set(prospective), set(self.ids.values()))
        self.assertIn({"type": "parent-child", "depends_on_id": self.sprint}, prospective[self.ids["dev"]]["dependencies"])
        self.assertIn({"type": "validates", "depends_on_id": self.ids["dev"]}, prospective[self.ids["qa"]]["dependencies"])

    def test_conflict_preview_prevents_attach_for_every_target(self):
        import bead_schema
        second = self.fixture.sprint(number=2)
        self.fixture.rows.pop(f"{second}.group-qa")
        # A bead sc-compose did not pour already sits at the first sprint's dev id.
        self.import_rows({"id": second, "title": "x-2: the work", "issue_type": "task"},
                         {"id": self.ids["dev"], "title": "hand-made", "issue_type": "task"})
        with (patch.object(groups.beads, "attach", side_effect=AssertionError("attach after a refused preview")),
              patch.object(bead_schema, "load_phase", return_value=[]),
              patch.object(bead_schema, "validate_phase", return_value=[])):
            code, report = self.main("--sprint", self.sprint, "--sprint", second)
        self.assertEqual(code, 2)
        error = report["targets"][0]["error"]
        self.assertEqual(error["code"], "BEADS_GRAPH_CONFLICT", error)
        self.assertIn(self.ids["dev"], error["message"])
        self.assertFalse(self.exists(f"{second}.group-dev"))

    def test_conflict_is_reported_and_its_receipt_retained(self):
        target = self.runner.sprint_target(self.sprint)
        self.runner.pour(target, preview=False)
        path = self.formula_dir / "sprint-group.formula.toml.j2"
        path.write_text(path.read_text().replace("Dev work for sprint", "Changed work for sprint"))
        with self.assertRaises(groups.TargetError) as caught:
            self.runner.pour(target, preview=True)
        self.assertEqual(caught.exception.code, "BEADS_GRAPH_CONFLICT")
        self.assertTrue(all(part in str(caught.exception) for part in (self.ids["dev"], "metadata.sc_compose_graph", "new ref")))
        receipt = json.loads(next((self.fixture.root / ".atm-bd/pour").glob("*.preview-attach.receipt.json")).read_text())
        self.assertEqual(receipt["outcome"], {"refused": {"code": "BEADS_GRAPH_CONFLICT"}})


if __name__ == "__main__":
    unittest.main()
