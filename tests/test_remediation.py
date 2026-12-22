"""Regression tests for bounded remediation safety rules (no live model/Sonar calls)."""

import hashlib
import json
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from src.remediation import decision as decision_module
from src.remediation import safety
from src.remediation import tirion_editor
from src.remediation import workflow


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def make_long_source(body_lines=47, extra="", collapsed=False):
    lines = ["def long_function(value):"]
    if collapsed:
        lines.append("    if not (isinstance(value, int) and value >= 0):")
    else:
        lines.extend([
            "    if not (",
            "        isinstance(value, int)",
            "        and value >= 0",
            "    ):",
        ])
    lines.extend(f"        value += {index}" for index in range(body_lines))
    lines.append("    return value")
    return "\n".join(lines) + "\n" + extra


LONG_SOURCE = make_long_source()
SHORT_SOURCE = make_long_source(collapsed=True)


def git(root, *args):
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )


def init_repo(root, *, include_test=True):
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "-q")
    git(root, "config", "user.name", "Synthetic User")
    git(root, "config", "user.email", "synthetic@example.test")
    (root / "src").mkdir(exist_ok=True)
    (root / "src" / "sample.py").write_text(LONG_SOURCE, encoding="utf-8")
    (root / ".gitignore").write_text("coverage.xml\n.coverage\n", encoding="utf-8")
    (root / ".sonarcloud.properties").write_text(
        "sonar.sources=src\nsonar.tests=tests\n", encoding="utf-8"
    )
    if include_test:
        (root / "tests").mkdir(exist_ok=True)
        (root / "tests" / "test_sample.py").write_text(
            "from src.sample import long_function\n\n"
            "def test_placeholder():\n    assert callable(long_function)\n",
            encoding="utf-8",
        )
    result = git(root, "add", ".")
    assert result.returncode == 0, result.stderr
    result = git(root, "commit", "-q", "-m", "initial")
    assert result.returncode == 0, result.stderr
    return root


def synthetic_sonar_result(repository, expected_revision):
    return {
        "status": "completed",
        "project_key": "nightowl-synthetic",
        "revision": expected_revision,
        "exit_code": 0,
        "quality_gate_status": "PASSED",
        "started_at": utc_now(),
        "finished_at": utc_now(),
        "duration_ms": 1,
        "work_directory": "synthetic-scanner-workdir",
        "output": "INFO: QUALITY GATE STATUS: PASSED",
    }


def synthetic_omega_result(decision, *, status="completed", exit_code=0):
    body = json.dumps(decision, indent=2)
    return {
        "status": status,
        "exit_code": exit_code,
        "session_id": "omega-synthetic-session",
        "duration_ms": 5,
        "output": "omega progress\n```json\n" + body + "\n```\n",
    }


def synthetic_tirion_result(*, status="completed", error=None):
    return {
        "status": status,
        "exit_code": 0 if status == "completed" else 1,
        "session_id": "sess_syntheticedit",
        "duration_ms": 5,
        "started_at": utc_now(),
        "finished_at": utc_now(),
        "outcome": {"status": status},
        "final_text": "DONE",
        "tool_calls": 1,
        "task_requests": [{
            "provider": "ollama",
            "provider_profile": "ollama",
            "model": "qwen2.5-coder:3b",
            "input_tokens": 10,
            "output_tokens": 5,
        }],
        "error": error,
        "result_json": {
            "tools": {"calls": 1, "successes": 1, "errors": 0, "denials": 0},
            "permissions": {"mode": "fail-on-ask"},
        },
        "stderr": "",
    }


def fake_test_verification(root, test_files, *, require_coverage=False, **kwargs):
    repository = Path(root)
    if require_coverage:
        (repository / "coverage.xml").write_text(
            '<?xml version="1.0" ?><coverage version="7.0"></coverage>',
            encoding="utf-8",
        )
    return {
        "status": "completed",
        "passed": True,
        "exit_code": 0,
        "started_at": utc_now(),
        "finished_at": utc_now(),
        "duration_ms": 1,
        "command": ["pytest", *test_files],
        "stdout": "1 passed\n",
        "stderr": "",
        "coverage": {"present": require_coverage, "error": None},
        "error": None,
    }


class SafetyRuleTests(unittest.TestCase):
    def test_supported_finding_selection_is_single_and_deterministic(self):
        scan = {
            "quality_issues": [
                {
                    "rule_id": "NW001", "type": "maintainability",
                    "severity": "medium", "file": "src/b.py", "line": 1,
                    "message": "Function 'b' is too long (80 lines).",
                },
                {
                    "rule_id": "NW001", "type": "maintainability",
                    "severity": "medium", "file": "tests/test_b.py", "line": 1,
                    "message": "Function 'test_b' is too long (51 lines).",
                },
                {
                    "rule_id": "NW001", "type": "maintainability",
                    "severity": "medium", "file": "src/a.py", "line": 4,
                    "message": "Function 'a' is too long (52 lines).",
                },
            ],
        }
        selected = safety.select_supported_finding(scan, "NW001")
        self.assertEqual(selected["file"], "src/a.py")
        self.assertEqual(selected["line"], 4)
        self.assertEqual(selected["source"]["kind"],
                         "deterministic_scanner_fallback")
        self.assertFalse(selected["source"]["sonarcloud"])
        with self.assertRaises(ValueError):
            safety.select_supported_finding(scan, "NW004")

    def test_protected_and_non_editable_paths_are_rejected(self):
        for path in (
            "tests/test_rules.py", ".github/workflows/ci.yml",
            "src/.env", "src/secrets.json", ".sonarcloud.properties",
            "src/../outside.py", "src\\quality\\rules.py", "README.md",
            "src/agents/evidence.py.bak", "src/credentials.py",
            "logs/frozen-validation-v3/coverage.xml", ".git/config",
            "docs/ARCHITECTURE.md", "scripts/run_monitor.py",
        ):
            self.assertTrue(safety.is_protected_path(path) or not
                            safety.is_editable_target_path(path), path)
        self.assertTrue(safety.is_editable_target_path("src/quality/rules.py"))
        self.assertFalse(safety.is_editable_target_path("src/quality/rules.txt"))
        self.assertFalse(safety.is_editable_target_path("src/quality/rules.py/../../x"))

    def test_finding_resolution_requires_same_function_and_limit(self):
        finding = {
            "rule_id": "NW001", "file": "src/quality/rules.py", "line": 104,
            "message": "Function 'detect_sum_divided_by_length' is too long (52 lines).",
        }
        before = "def detect_sum_divided_by_length():\n" + "\n".join(
            f"    x{index} = {index}" for index in range(50)
        ) + "\n    return 1\n"
        after = "def detect_sum_divided_by_length():\n" + "\n".join(
            f"    x{index} = {index}" for index in range(48)
        ) + "\n    return 1\n"
        still_long = safety.finding_is_resolved(finding, before, [finding])
        self.assertFalse(still_long["resolved"])
        resolved = safety.finding_is_resolved(finding, after, [])
        self.assertTrue(resolved["resolved"])
        self.assertEqual(resolved["after_length"], 50)
        renamed = safety.finding_is_resolved(
            finding, after.replace("detect_sum_divided_by_length", "other"), []
        )
        self.assertFalse(renamed["resolved"])
        self.assertIn("removed or renamed", renamed["error"])
        syntax_error = safety.finding_is_resolved(finding, "def broken(:\n", [])
        self.assertFalse(syntax_error["resolved"])

    def test_ast_equivalence_accepts_formatting_only_change(self):
        self.assertTrue(safety.source_ast_is_equivalent(LONG_SOURCE, SHORT_SOURCE))
        self.assertFalse(safety.source_ast_is_equivalent(
            LONG_SOURCE, SHORT_SOURCE.replace("value >= 0", "value > 0")
        ))
        self.assertFalse(safety.source_ast_is_equivalent(LONG_SOURCE, "def broken(:\n"))

    def test_decision_parser_is_strict_and_requires_exact_finding(self):
        finding = {
            "rule_id": "NW001", "file": "src/a.py", "line": 3,
            "severity": "medium",
            "message": "Function 'a' is too long (52 lines).",
        }
        decision = {
            "applicable": True, "rule_id": "NW001", "target_file": "src/a.py",
            "finding_line": 3, "summary": "Shorten function.",
            "instructions": "Remove two blank lines.",
        }
        parsed = decision_module.parse_decision_output(
            "prefix\n```json\n" + json.dumps(decision) + "\n```", finding
        )
        self.assertTrue(parsed["structured"])
        mismatched = dict(decision, target_file="tests/test_a.py")
        parsed = decision_module.parse_decision_output(json.dumps(mismatched), finding)
        self.assertFalse(parsed["structured"])
        missing = dict(decision)
        missing.pop("instructions")
        parsed = decision_module.parse_decision_output(json.dumps(missing), finding)
        self.assertFalse(parsed["structured"])
        wrong_type = dict(decision, finding_line="3")
        parsed = decision_module.parse_decision_output(json.dumps(wrong_type), finding)
        self.assertFalse(parsed["structured"])
        parsed = decision_module.parse_decision_output("no json here", finding)
        self.assertFalse(parsed["structured"])

    def test_tirion_editor_command_is_build_mode_allowlisted_and_bounded(self):
        command = tirion_editor.build_tirion_remediation_command(
            321, "instructions.txt", "tirion-test.exe"
        )
        self.assertEqual(command[0], "tirion-test.exe")
        self.assertEqual(command[command.index("--mode") + 1], "build")
        self.assertEqual(command[command.index("--access") + 1], "workspace")
        allowed = [
            command[index + 1]
            for index, value in enumerate(command)
            if value == "--allow-tool"
        ]
        self.assertEqual(allowed, ["read_slice", "write_file"])
        self.assertIn("--deny-tool", command)
        self.assertEqual(command[command.index("--deny-tool") + 1], "shell")
        self.assertEqual(command[command.index("--build-base-model") + 1], "qwen2.5:3b")
        self.assertIn("--instructions-file", command)
        self.assertNotIn("--extra-instructions", command)
        self.assertEqual(command[command.index("--max-model-requests") + 1], "4")
        self.assertIn("--no-subagents", command)
        self.assertIn("--ephemeral", command)
        self.assertEqual(command[command.index("--prompt-permission-mode") + 1],
                         "fail-on-ask")
        self.assertEqual(command[command.index("--timeout") + 1], "321")


class DiffInspectionTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = init_repo(Path(self.temp_dir.name) / "repo")
        self.addCleanup(self.temp_dir.cleanup)
        self.target = self.root / "src" / "sample.py"
        self.before_sha = hashlib.sha256(self.target.read_bytes()).hexdigest()

    def test_accepts_exactly_one_valid_target_modification(self):
        self.target.write_text(SHORT_SOURCE, encoding="utf-8")
        result = safety.inspect_candidate_diff(
            self.root, "src/sample.py", self.before_sha
        )
        self.assertTrue(result["safe"], result["errors"])
        self.assertEqual(result["changed_paths"], ["src/sample.py"])
        self.assertIn("def long_function", result["diff"])

    def test_rejects_no_change(self):
        result = safety.inspect_candidate_diff(
            self.root, "src/sample.py", self.before_sha
        )
        self.assertFalse(result["safe"])
        self.assertTrue(any("no actual file modification" in error
                            for error in result["errors"]))

    def test_rejects_protected_or_unrelated_changes(self):
        self.target.write_text(SHORT_SOURCE, encoding="utf-8")
        (self.root / "tests" / "test_sample.py").write_text(
            "# changed test\n", encoding="utf-8"
        )
        result = safety.inspect_candidate_diff(
            self.root, "src/sample.py", self.before_sha
        )
        self.assertFalse(result["safe"])
        self.assertTrue(any("Protected path" in error for error in result["errors"]))
        self.assertTrue(any("exactly the selected target file" in error
                            for error in result["errors"]))

    def test_rejects_syntax_error(self):
        self.target.write_text("def broken(:\n", encoding="utf-8")
        result = safety.inspect_candidate_diff(
            self.root, "src/sample.py", self.before_sha
        )
        self.assertFalse(result["safe"])
        self.assertTrue(any("syntax error" in error for error in result["errors"]))

    def test_rejects_new_untracked_file_alongside_edit(self):
        self.target.write_text(SHORT_SOURCE, encoding="utf-8")
        (self.root / "src" / "extra.py").write_text("x = 1\n", encoding="utf-8")
        result = safety.inspect_candidate_diff(
            self.root, "src/sample.py", self.before_sha
        )
        self.assertFalse(result["safe"])
        self.assertIn("src/extra.py", result["changed_paths"])


class WorkflowSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = init_repo(Path(self.temp_dir.name) / "repo")
        self.addCleanup(self.temp_dir.cleanup)
        self.original_source = (self.root / "src" / "sample.py").read_text(
            encoding="utf-8"
        )
        self.original_head = git(self.root, "rev-parse", "HEAD").stdout.strip()
        self.original_status = git(self.root, "status", "--porcelain").stdout

    def decision_payload(self, **overrides):
        payload = {
            "applicable": True,
            "rule_id": "NW001",
            "target_file": "src/sample.py",
            "finding_line": 1,
            "summary": "Reduce the long function below 50 lines.",
            "instructions": "Remove two statements without changing behavior.",
        }
        payload.update(overrides)
        return payload

    def run_workflow(
        self,
        *,
        decision_payload=None,
        omega_result=None,
        tirion_side_effect=None,
        tirion_result=None,
        sonar_side_effect=None,
        test_side_effect=None,
        rule_id="NW001",
    ):
        if decision_payload is None:
            decision_payload = self.decision_payload()
        if omega_result is None:
            omega_result = synthetic_omega_result(decision_payload)
        if tirion_side_effect is None:
            def tirion_side_effect(task, workspace, target_file, timeout_seconds):
                Path(workspace, *target_file.split("/")).write_text(
                    SHORT_SOURCE, encoding="utf-8"
                )
                return synthetic_tirion_result()
        if tirion_result is not None:
            def tirion_side_effect(task, workspace, target_file, timeout_seconds):
                return tirion_result
        if sonar_side_effect is None:
            sonar_side_effect = synthetic_sonar_result
        if test_side_effect is None:
            test_side_effect = fake_test_verification
        calls = {"omega": 0, "tirion": 0, "sonar": 0, "tests": 0}

        def counting_omega(**kwargs):
            calls["omega"] += 1
            return omega_result

        def counting_tirion(**kwargs):
            calls["tirion"] += 1
            return tirion_side_effect(**kwargs)

        def counting_sonar(*args, **kwargs):
            calls["sonar"] += 1
            return sonar_side_effect(*args, **kwargs)

        def counting_tests(*args, **kwargs):
            calls["tests"] += 1
            return test_side_effect(*args, **kwargs)

        with patch.object(workflow, "run_omega_review", side_effect=counting_omega), \
                patch.object(workflow, "run_tirion_remediation", side_effect=counting_tirion), \
                patch.object(workflow, "run_sonarqube_cloud_analysis", side_effect=counting_sonar), \
                patch.object(workflow, "run_test_verification", side_effect=counting_tests):
            result = workflow.run_bounded_remediation(
                str(self.root), rule_id, omega_timeout_seconds=1,
                tirion_timeout_seconds=1, test_timeout_seconds=1,
            )
        return result, calls

    def assert_original_preserved(self, result):
        self.assertTrue(result["original_working_tree_untouched"])
        self.assertEqual(
            (self.root / "src" / "sample.py").read_text(encoding="utf-8"),
            self.original_source,
        )
        self.assertEqual(git(self.root, "rev-parse", "HEAD").stdout.strip(),
                         self.original_head)
        self.assertEqual(git(self.root, "status", "--porcelain").stdout,
                         self.original_status)

    def test_happy_path_accepts_with_evidence_and_isolated_branch(self):
        result, calls = self.run_workflow()
        self.assertEqual(result["status"], "accepted", result)
        self.assertTrue(result["accepted"])
        self.assertEqual(calls, {"omega": 1, "tirion": 1, "sonar": 2, "tests": 3})
        self.assertEqual(result["limits"]["max_repair_attempts"], 1)
        self.assertFalse(result["limits"]["automatic_push"])
        self.assertTrue(result["diff"]["safe"])
        self.assertEqual(result["diff"]["changed_paths"], ["src/sample.py"])
        self.assertEqual(result["diff"]["committed_diff"].strip() != "", True)
        self.assertTrue(result["resolution"]["resolved"])
        self.assertFalse(result["resolution"]["new_target_file_issues"])
        self.assertTrue(result["sonarqube"]["quality_gate_not_regressed"])
        self.assertEqual(result["sonarqube"]["before"]["quality_gate_status"], "PASSED")
        self.assertEqual(result["sonarqube"]["after"]["quality_gate_status"], "PASSED")
        self.assertTrue(result["cleanup"]["branch_preserved"])
        self.assertIn("candidate_worktree", result["cleanup"]["worktrees_removed"])
        branch = result["repository"]["worktrees"]["branch"]
        branch_head = git(
            self.root, "rev-parse", f"refs/heads/{branch}"
        ).stdout.strip()
        self.assertEqual(branch_head, result["commit"]["revision"])
        self.assertEqual(
            git(self.root, "rev-parse", f"{branch}^").stdout.strip(),
            self.original_head,
        )
        self.assert_original_preserved(result)

    def test_omega_not_applicable_rejects_without_tirion_call(self):
        decision = self.decision_payload(applicable=False)
        result, calls = self.run_workflow(
            decision_payload=decision, omega_result=synthetic_omega_result(decision)
        )
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(result["rejected_stage"], "omega_decision")
        self.assertEqual(calls["tirion"], 0)
        self.assertIsNone(result["commit"])
        self.assertTrue(result["cleanup"]["branch_deleted"])
        self.assert_original_preserved(result)

    def test_invalid_omega_json_rejects_before_tirion(self):
        result, calls = self.run_workflow(
            omega_result={"status": "completed", "exit_code": 0,
                          "session_id": "omega-synthetic-session",
                          "duration_ms": 5, "output": "not json"}
        )
        self.assertEqual(result["rejected_stage"], "omega_decision")
        self.assertEqual(calls["tirion"], 0)
        self.assert_original_preserved(result)

    def test_omega_targeting_protected_test_file_rejects(self):
        decision = self.decision_payload(target_file="tests/test_sample.py")
        result, calls = self.run_workflow(
            decision_payload=decision,
            omega_result=synthetic_omega_result(decision),
        )
        self.assertEqual(result["rejected_stage"], "omega_decision")
        self.assertEqual(calls["tirion"], 0)
        self.assert_original_preserved(result)

    def test_unexpected_tirion_exception_rejects_closed(self):
        def side_effect(**kwargs):
            raise RuntimeError("synthetic editor crash")

        result, calls = self.run_workflow(tirion_side_effect=side_effect)
        self.assertEqual(result["status"], "rejected")
        self.assertFalse(result["accepted"])
        self.assertEqual(result["rejected_stage"], "tirion_edit")
        self.assertIn("synthetic editor crash", result["rejection_reasons"][0])
        self.assertEqual(calls["tirion"], 1)
        self.assertIsNone(result["commit"])
        self.assert_original_preserved(result)

    def test_tirion_no_actual_change_rejects(self):
        result, calls = self.run_workflow(
            tirion_side_effect=lambda **kwargs: synthetic_tirion_result()
        )
        self.assertEqual(result["rejected_stage"], "diff_safety")
        self.assertTrue(any("no actual file modification" in reason
                            for reason in result["rejection_reasons"]))
        self.assertEqual(calls["tirion"], 1)
        self.assertIsNone(result["commit"])
        self.assert_original_preserved(result)

    def test_tirion_protected_test_edit_rejects(self):
        def side_effect(task, workspace, target_file, timeout_seconds):
            candidate = Path(workspace)
            candidate.joinpath("src", "sample.py").write_text(
                SHORT_SOURCE, encoding="utf-8"
            )
            candidate.joinpath("tests", "test_sample.py").write_text(
                "# tampered test\n", encoding="utf-8"
            )
            return synthetic_tirion_result()

        result, _ = self.run_workflow(tirion_side_effect=side_effect)
        self.assertEqual(result["rejected_stage"], "diff_safety")
        self.assertTrue(any("Protected path was modified" in reason
                            for reason in result["rejection_reasons"]))
        self.assertIsNone(result["commit"])
        self.assert_original_preserved(result)

    def test_tirion_failed_status_rejects_even_if_file_changed(self):
        def side_effect(task, workspace, target_file, timeout_seconds):
            Path(workspace, *target_file.split("/")).write_text(
                SHORT_SOURCE, encoding="utf-8"
            )
            return synthetic_tirion_result(
                status="timed_out", error="synthetic timeout"
            )

        result, _ = self.run_workflow(tirion_side_effect=side_effect)
        self.assertEqual(result["rejected_stage"], "tirion_edit")
        self.assertIn("synthetic timeout", result["rejection_reasons"][0])
        self.assertTrue(result["diff"]["safe"])
        self.assertIsNone(result["commit"])
        self.assert_original_preserved(result)

    def test_semantic_change_rejected_at_diff_safety(self):
        changed = SHORT_SOURCE.replace("value >= 0", "value > 0")
        result, calls = self.run_workflow(
            tirion_side_effect=lambda task, workspace, target_file, timeout_seconds:
                (Path(workspace, *target_file.split("/")).write_text(
                    changed, encoding="utf-8"
                ), synthetic_tirion_result())[1]
        )
        self.assertEqual(result["rejected_stage"], "diff_safety")
        self.assertFalse(result["diff"]["ast_semantics_preserved"])
        self.assertEqual(calls["tirion"], 1)
        self.assertIsNone(result["commit"])
        self.assert_original_preserved(result)

    def test_unresolved_finding_rejects(self):
        # A safe edit that changes bytes but does not shorten the reported function.
        changed = LONG_SOURCE + "\n# harmless comment\n"
        result, _ = self.run_workflow(
            tirion_side_effect=lambda task, workspace, target_file, timeout_seconds:
                (Path(workspace, *target_file.split("/")).write_text(
                    changed, encoding="utf-8"
                ), synthetic_tirion_result())[1]
        )
        self.assertEqual(result["rejected_stage"], "finding_resolution")
        self.assertFalse(result["resolution"]["resolved"])
        self.assert_original_preserved(result)

    def test_new_deterministic_issue_rejects(self):
        changed = make_long_source(collapsed=True, extra="# TODO: synthetic marker\n")
        result, _ = self.run_workflow(
            tirion_side_effect=lambda task, workspace, target_file, timeout_seconds:
                (Path(workspace, *target_file.split("/")).write_text(
                    changed, encoding="utf-8"
                ), synthetic_tirion_result())[1]
        )
        self.assertEqual(result["rejected_stage"], "finding_resolution")
        self.assertTrue(result["resolution"]["new_target_file_issues"])
        self.assertEqual(
            result["resolution"]["new_target_file_issues"][0]["rule_id"], "NW003"
        )
        self.assert_original_preserved(result)

    def test_relevant_test_failure_rejects(self):
        def failing_tests(root, test_files, *, require_coverage=False, **kwargs):
            if require_coverage:
                return fake_test_verification(
                    root, test_files, require_coverage=True
                )
            return {
                "status": "failed", "passed": False, "exit_code": 1,
                "started_at": utc_now(), "finished_at": utc_now(),
                "duration_ms": 1, "command": ["pytest"], "stdout": "failed\n",
                "stderr": "", "coverage": {"present": False},
                "error": "Command exited non-zero.",
            }

        result, _ = self.run_workflow(test_side_effect=failing_tests)
        self.assertEqual(result["rejected_stage"], "relevant_tests")
        self.assertTrue(result["cleanup"]["branch_preserved"])
        self.assert_original_preserved(result)

    def test_sonar_before_failure_rejects_before_models(self):
        def failed_sonar(repository, expected_revision):
            return {
                "status": "failed", "project_key": "nightowl-synthetic",
                "revision": expected_revision, "exit_code": 1,
                "quality_gate_status": "FAILED", "started_at": utc_now(),
                "finished_at": utc_now(), "duration_ms": 1,
                "work_directory": "synthetic", "output": "gate failed",
            }

        result, calls = self.run_workflow(sonar_side_effect=failed_sonar)
        self.assertEqual(result["rejected_stage"], "sonarqube_before")
        self.assertEqual(calls["omega"], 0)
        self.assertEqual(calls["tirion"], 0)
        self.assert_original_preserved(result)

    def test_sonar_after_failure_rejects_and_preserves_branch(self):
        calls = {"count": 0}

        def sonar_side_effect(repository, expected_revision):
            calls["count"] += 1
            if calls["count"] == 1:
                return synthetic_sonar_result(repository, expected_revision)
            return {
                "status": "failed", "project_key": "nightowl-synthetic",
                "revision": expected_revision, "exit_code": 1,
                "quality_gate_status": "FAILED", "started_at": utc_now(),
                "finished_at": utc_now(), "duration_ms": 1,
                "work_directory": "synthetic", "output": "Quality gate failed",
            }

        result, _ = self.run_workflow(sonar_side_effect=sonar_side_effect)
        self.assertEqual(result["rejected_stage"], "sonarqube_after")
        self.assertTrue(result["cleanup"]["branch_preserved"])
        self.assert_original_preserved(result)

    def test_baseline_test_failure_rejects_before_models(self):
        def failing_baseline(root, test_files, *, require_coverage=False, **kwargs):
            if require_coverage:
                return {
                    "status": "failed", "passed": False, "exit_code": 1,
                    "started_at": utc_now(), "finished_at": utc_now(),
                    "duration_ms": 1, "command": ["pytest"],
                    "stdout": "baseline failed\n", "stderr": "",
                    "coverage": {"present": False},
                    "error": "Baseline tests failed.",
                }
            return fake_test_verification(root, test_files, **kwargs)

        result, calls = self.run_workflow(test_side_effect=failing_baseline)
        self.assertEqual(result["rejected_stage"], "baseline_tests")
        self.assertEqual(calls["omega"], 0)
        self.assertEqual(calls["tirion"], 0)
        self.assert_original_preserved(result)

    def test_missing_relevant_test_module_rejects_before_models(self):
        empty_repo = init_repo(
            Path(self.temp_dir.name) / "no-tests", include_test=False
        )
        with patch.object(workflow, "run_omega_review") as omega, \
                patch.object(workflow, "run_tirion_remediation") as tirion, \
                patch.object(workflow, "run_sonarqube_cloud_analysis") as sonar:
            missing = workflow.run_bounded_remediation(str(empty_repo))
        self.assertEqual(missing["rejected_stage"], "verification_unavailable")
        self.assertFalse(missing["accepted"])
        omega.assert_not_called()
        tirion.assert_not_called()
        sonar.assert_not_called()

    def test_unsupported_rule_rejects(self):
        result, calls = self.run_workflow(rule_id="NW004")
        self.assertEqual(result["rejected_stage"], "finding_selection")
        self.assertEqual(calls["omega"], 0)
        self.assert_original_preserved(result)


class SecretRedactionTests(unittest.TestCase):
    """Tests for subprocess output secret redaction (synthetic secrets only)."""

    def test_redact_removes_environment_secret_values(self):
        from src.remediation.workflow import _redact_output
        token = "synthetic-super-secret-token-value-12345"
        with patch.dict("os.environ", {"SONAR_TOKEN": token}, clear=False):
            result = _redact_output(f"Scanner output: TOKEN={token} more text")
        self.assertNotIn(token, result)
        self.assertIn("[REDACTED]", result)

    def test_redact_removes_inline_secret_assignments(self):
        from src.remediation.workflow import _redact_output
        secret = "synthetic-api-key-abcdef-98765"
        result = _redact_output(f"api_key={secret}; other=safe")
        self.assertNotIn(secret, result)
        self.assertIn("[REDACTED]", result)
        self.assertIn("other=safe", result)

    def test_redact_leaves_non_secret_text_unchanged(self):
        from src.remediation.workflow import _redact_output
        text = "Build completed successfully. Exit code 0."
        result = _redact_output(text)
        self.assertEqual(result, text)

    def test_redact_handles_empty_and_none(self):
        from src.remediation.workflow import _redact_output
        self.assertEqual(_redact_output(""), "")
        self.assertEqual(_redact_output(None), None)

    def test_tirion_redact_removes_environment_secret_values(self):
        from src.remediation.tirion_editor import _redact_output
        token = "synthetic-omega-secret-value-12345"
        with patch.dict("os.environ", {"OMEGA_API_KEY": token}, clear=False):
            result = _redact_output(f"Omega error: token={token} failed")
        self.assertNotIn(token, result)
        self.assertIn("[REDACTED]", result)


class SecretRedactionIntegrationTests(unittest.TestCase):
    """Integration tests for subprocess output redaction across git/diff paths.

    Uses synthetic secrets only; never real credentials.
    """

    def setUp(self):
        self.token = "synthetic-ghp-token-abcdef1234567890"
        self.api_secret = "synthetic-sk-api-secret-0987654321"

    def _fake_completed_process(self, returncode, stdout=b"", stderr=b""):
        proc = type("FakeProc", (), {})()
        proc.returncode = returncode
        proc.stdout = stdout
        proc.stderr = stderr
        return proc

    def test_git_text_stderr_redacts_credential_url(self):
        """Git failure stderr containing a credential-bearing URL is redacted."""
        from src.remediation.workflow import _git_text
        fake_proc = self._fake_completed_process(
            128,
            stdout=b"",
            stderr=f"fatal: unable to access 'https://user:{self.token}@github.com/org/repo/': "
                   f"The requested URL returned error: 403".encode("utf-8"),
        )
        with patch("src.remediation.workflow._git", return_value=fake_proc):
            _, error = _git_text(Path("/tmp/fake"), ["remote", "add", "origin", "x"])
        self.assertIsNotNone(error)
        self.assertNotIn(self.token, error)
        self.assertIn("[REDACTED]", error)

    def test_git_text_stderr_redacts_inline_secret_assignment(self):
        """Git failure stderr containing KEY=secret is redacted."""
        from src.remediation.workflow import _git_text
        fake_proc = self._fake_completed_process(
            1,
            stdout=b"",
            stderr=f"error: authentication failed; api_key={self.api_secret}".encode("utf-8"),
        )
        with patch("src.remediation.workflow._git", return_value=fake_proc):
            _, error = _git_text(Path("/tmp/fake"), ["fetch", "origin"])
        self.assertIsNotNone(error)
        self.assertNotIn(self.api_secret, error)
        self.assertIn("[REDACTED]", error)

    def test_git_text_failure_message_redacted(self):
        """Git command failure error message itself does not leak secrets."""
        from src.remediation.workflow import _git_text
        fake_proc = self._fake_completed_process(
            1,
            stdout=b"",
            stderr=f"fatal: {self.token} is not a valid object name".encode("utf-8"),
        )
        with patch.dict("os.environ", {"GH_TOKEN": self.token}, clear=False), \
                patch("src.remediation.workflow._git", return_value=fake_proc):
            _, error = _git_text(Path("/tmp/fake"), ["rev-parse", self.token])
        self.assertIsNotNone(error)
        self.assertNotIn(self.token, error)
        self.assertIn("[REDACTED]", error)

    def test_git_text_success_stdout_preserved(self):
        """Successful git stdout (non-secret) is preserved unchanged."""
        from src.remediation.workflow import _git_text
        fake_proc = self._fake_completed_process(
            0,
            stdout=b"a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2\n",
            stderr=b"",
        )
        with patch("src.remediation.workflow._git", return_value=fake_proc):
            output, error = _git_text(Path("/tmp/fake"), ["rev-parse", "HEAD"])
        self.assertIsNone(error)
        self.assertEqual(output, "a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2")

    def test_run_command_timeout_redacts_stderr(self):
        """_run_command timeout path redacts stderr containing secrets."""
        from src.remediation.workflow import _run_command
        from pathlib import Path
        fake_timeout = subprocess.TimeoutExpired(cmd="git", timeout=30)
        fake_timeout.stdout = "partial output\n"
        fake_timeout.stderr = f"killed after timeout; token={self.token}"
        with patch("src.remediation.workflow.subprocess.run", side_effect=fake_timeout):
            result = _run_command(["git", "clone", "x"], Path("/tmp/fake"))
        self.assertEqual(result["status"], "timed_out")
        self.assertNotIn(self.token, result["stderr"])
        self.assertIn("[REDACTED]", result["stderr"])

    def test_run_command_multiline_output_redacted(self):
        """Multiline subprocess output with secrets is redacted line by line."""
        from src.remediation.workflow import _run_command
        from pathlib import Path
        multiline = (
            "Step 1 complete\n"
            f"SONAR_TOKEN={self.token}\n"
            "Step 2 complete\n"
            f"api_key={self.api_secret}\n"
            "Step 3 complete\n"
        )
        fake_proc = self._fake_completed_process(0, stdout=multiline, stderr="")
        with patch("src.remediation.workflow.subprocess.run", return_value=fake_proc):
            result = _run_command(["git", "log"], Path("/tmp/fake"))
        self.assertEqual(result["status"], "completed")
        self.assertNotIn(self.token, result["stdout"])
        self.assertNotIn(self.api_secret, result["stdout"])
        self.assertEqual(result["stdout"].count("[REDACTED]"), 2)
        self.assertIn("Step 1 complete", result["stdout"])
        self.assertIn("Step 3 complete", result["stdout"])

    def test_run_command_json_output_redacted(self):
        """JSON-formatted subprocess output with secrets is redacted."""
        from src.remediation.workflow import _run_command
        from pathlib import Path
        json_output = (
            '{"status": "error", "detail": "'
            "invalid token ghp_abcdef1234567890 for key sk_live_0987654321"
            '"}'
        )
        fake_proc = self._fake_completed_process(0, stdout=json_output, stderr="")
        with patch("src.remediation.workflow.subprocess.run", return_value=fake_proc):
            result = _run_command(["git", "some-json-cmd"], Path("/tmp/fake"))
        self.assertEqual(result["status"], "completed")
        self.assertNotIn("ghp_abcdef1234567890", result["stdout"])
        self.assertNotIn("sk_live_0987654321", result["stdout"])
        self.assertEqual(result["stdout"].count("[REDACTED]"), 2)

    def test_inspect_candidate_diff_redacts_secret_in_diff(self):
        """Git diff output containing a hardcoded secret is redacted."""
        from src.remediation import safety
        diff_text = (
            "diff --git a/src/sample.py b/src/sample.py\n"
            "+    API_KEY = \"" + self.token + "\"\n"
            "-    API_KEY = \"old\"\n"
        )
        fake_proc = self._fake_completed_process(
            0, stdout=diff_text.encode("utf-8"), stderr=b""
        )

        with patch("src.remediation.safety._status_paths",
                   return_value=([{"status": " M", "path": "src/sample.py"}], None)), \
                patch("src.remediation.safety._run_git", return_value=fake_proc):
            result = safety.inspect_candidate_diff(
                Path("/tmp/fake"), "src/sample.py", "before-sha"
            )
        self.assertNotIn(self.token, result["diff"])
        self.assertIn("[REDACTED]", result["diff"])

    def test_inspect_candidate_diff_preserves_non_secret_diff(self):
        """Ordinary git diff output is preserved unchanged."""
        from src.remediation import safety
        diff_text = (
            "diff --git a/src/sample.py b/src/sample.py\n"
            "@@ -1,3 +1,3 @@\n"
            "-def old():\n"
            "+def new():\n"
        )
        fake_proc = self._fake_completed_process(
            0, stdout=diff_text.encode("utf-8"), stderr=b""
        )

        with patch("src.remediation.safety._status_paths",
                   return_value=([{"status": " M", "path": "src/sample.py"}], None)), \
                patch("src.remediation.safety._run_git", return_value=fake_proc):
            result = safety.inspect_candidate_diff(
                Path("/tmp/fake"), "src/sample.py", "different-sha"
            )
        self.assertIn("def old()", result["diff"])
        self.assertIn("def new()", result["diff"])
        self.assertNotIn("[REDACTED]", result["diff"])

    def test_safety_redact_removes_environment_secret_values(self):
        """safety._redact_output redacts env var values matching secret markers."""
        from src.remediation.safety import _redact_output
        with patch.dict("os.environ", {"SONAR_TOKEN": self.token}, clear=False):
            result = _redact_output(f"Scanner output: TOKEN={self.token} more text")
        self.assertNotIn(self.token, result)
        self.assertIn("[REDACTED]", result)

    def test_safety_redact_removes_credential_url(self):
        """safety._redact_output redacts credential-bearing URLs in inline form."""
        from src.remediation.safety import _redact_output
        url = f"https://user:{self.token}@github.com/org/repo.git"
        result = _redact_output(f"fatal: unable to access '{url}': 403")
        self.assertNotIn(self.token, result)
        self.assertIn("[REDACTED]", result)
        self.assertIn("https://user:", result)
        self.assertIn("@github.com/org/repo.git", result)


class TirionEditorExecutionTests(unittest.TestCase):
    """Tests for run_tirion_remediation using mocked subprocess execution.

    Never invokes a real Tirion process or Ollama model.
    """

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.addCleanup(self.temp_dir.cleanup)
        self.target_file = "src/sample.py"
        self.task = "Apply a minimal fix to src/sample.py."
        self.cli_path = str(self.root / "tirion.exe")

    def _fake_proc(self, returncode, stdout=b"", stderr=b""):
        proc = type("FakeProc", (), {})()
        proc.returncode = returncode
        proc.stdout = stdout
        proc.stderr = stderr
        return proc

    def _valid_result_json(self, session_id="sess-tirion-001"):
        return {
            "schema_version": 1,
            "session_id": session_id,
            "outcome": {"status": "completed"},
            "final_text": "Fixed the long function.",
            "tools": {"calls": 1},
            "usage": {
                "turn": {
                    "provider_requests": [{
                        "lane": "task",
                        "requested_provider": "ollama",
                        "provider_profile": "ollama",
                        "requested_model": "qwen2.5:3b",
                        "response_accepted": True,
                        "settlement": "settled",
                        "input_tokens": 100,
                        "output_tokens": 50,
                    }]
                }
            },
        }

    def test_successful_execution_returns_completed_evidence(self):
        stdout = json.dumps(self._valid_result_json()).encode("utf-8")
        fake_proc = self._fake_proc(0, stdout=stdout, stderr=b"")
        with patch.object(tirion_editor, "resolve_tirion_cli", return_value=self.cli_path), \
                patch.object(tirion_editor, "_preflight_local_route", return_value=None), \
                patch.object(tirion_editor, "_execute_tirion", return_value=fake_proc):
            result = tirion_editor.run_tirion_remediation(
                self.task, str(self.root), self.target_file, timeout_seconds=60
            )
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(result["session_id"], "sess-tirion-001")
        self.assertEqual(result["final_text"], "Fixed the long function.")
        self.assertEqual(result["tool_calls"], 1)
        self.assertEqual(result["task_requests"][0]["model"], "qwen2.5:3b")
        self.assertIsNone(result["error"])
        self.assertIsInstance(result["evidence"], dict)

    def test_malformed_output_zero_exit_is_invalid_output(self):
        fake_proc = self._fake_proc(0, stdout=b"not json", stderr=b"")
        with patch.object(tirion_editor, "resolve_tirion_cli", return_value=self.cli_path), \
                patch.object(tirion_editor, "_preflight_local_route", return_value=None), \
                patch.object(tirion_editor, "_execute_tirion", return_value=fake_proc):
            result = tirion_editor.run_tirion_remediation(
                self.task, str(self.root), self.target_file
            )
        self.assertEqual(result["status"], "invalid_output")
        self.assertEqual(result["exit_code"], 0)
        self.assertIn("valid result JSON", result["error"])

    def test_nonzero_exit_invalid_output_is_failed(self):
        fake_proc = self._fake_proc(1, stdout=b"garbage", stderr=b"boom")
        with patch.object(tirion_editor, "resolve_tirion_cli", return_value=self.cli_path), \
                patch.object(tirion_editor, "_preflight_local_route", return_value=None), \
                patch.object(tirion_editor, "_execute_tirion", return_value=fake_proc):
            result = tirion_editor.run_tirion_remediation(
                self.task, str(self.root), self.target_file
            )
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["exit_code"], 1)

    def test_timeout_returns_timed_out(self):
        timeout_error = subprocess.TimeoutExpired(cmd="tirion", timeout=60)
        timeout_error.stdout = b"partial"
        timeout_error.stderr = b"killed"
        with patch.object(tirion_editor, "resolve_tirion_cli", return_value=self.cli_path), \
                patch.object(tirion_editor, "_preflight_local_route", return_value=None), \
                patch.object(tirion_editor, "_execute_tirion", side_effect=timeout_error):
            result = tirion_editor.run_tirion_remediation(
                self.task, str(self.root), self.target_file, timeout_seconds=60
            )
        self.assertEqual(result["status"], "timed_out")
        self.assertIsNone(result["exit_code"])
        self.assertIn("exceeded the bounded process timeout", result["error"])

    def test_missing_executable_during_execution(self):
        with patch.object(tirion_editor, "resolve_tirion_cli", return_value=self.cli_path), \
                patch.object(tirion_editor, "_preflight_local_route", return_value=None), \
                patch.object(tirion_editor, "_execute_tirion", side_effect=FileNotFoundError("tirion")):
            result = tirion_editor.run_tirion_remediation(
                self.task, str(self.root), self.target_file
            )
        self.assertEqual(result["status"], "unavailable")
        self.assertIn("Tirion CLI executable was not found", result["error"])

    def test_cli_not_found_resolution(self):
        with patch.object(tirion_editor, "resolve_tirion_cli", side_effect=FileNotFoundError("not on PATH")):
            result = tirion_editor.run_tirion_remediation(
                self.task, str(self.root), self.target_file
            )
        self.assertEqual(result["status"], "unavailable")

    def test_nonlocal_route_is_blocked(self):
        with patch.object(tirion_editor, "resolve_tirion_cli", return_value=self.cli_path), \
                patch.object(tirion_editor, "_preflight_local_route",
                             return_value="Tirion effective provider could not be verified as local Ollama."):
            result = tirion_editor.run_tirion_remediation(
                self.task, str(self.root), self.target_file
            )
        self.assertEqual(result["status"], "blocked")
        self.assertIn("provider could not be verified", result["error"])

    def test_empty_task_raises_value_error(self):
        with self.assertRaises(ValueError):
            tirion_editor.run_tirion_remediation("", str(self.root), self.target_file)

    def test_invalid_target_file_raises_value_error(self):
        with self.assertRaises(ValueError):
            tirion_editor.run_tirion_remediation(
                self.task, str(self.root), "tests/test_sample.py"
            )

    def test_invalid_timeout_raises_value_error(self):
        with self.assertRaises(ValueError):
            tirion_editor.run_tirion_remediation(
                self.task, str(self.root), self.target_file, timeout_seconds=0
            )
        with self.assertRaises(ValueError):
            tirion_editor.run_tirion_remediation(
                self.task, str(self.root), self.target_file, timeout_seconds="not-int"
            )

    def test_stdout_stderr_secret_redaction(self):
        token = "synthetic-tirion-token-abcdef123456"
        result_json = dict(self._valid_result_json())
        stdout = (json.dumps(result_json) + "\nTOKEN=" + token).encode("utf-8")
        fake_proc = self._fake_proc(0, stdout=stdout, stderr=b"")
        with patch.object(tirion_editor, "resolve_tirion_cli", return_value=self.cli_path), \
                patch.object(tirion_editor, "_preflight_local_route", return_value=None), \
                patch.object(tirion_editor, "_execute_tirion", return_value=fake_proc):
            result = tirion_editor.run_tirion_remediation(
                self.task, str(self.root), self.target_file
            )
        self.assertNotIn(token, result["stdout"])
        self.assertNotIn(token, result["output"])
        self.assertIn("[REDACTED]", result["stdout"])

    def test_session_id_mismatch_fails(self):
        result_json = dict(self._valid_result_json(), session_id="sess-from-json")
        stdout = json.dumps(result_json).encode("utf-8")
        stderr = b"tirion: session sess-from-banner"
        fake_proc = self._fake_proc(0, stdout=stdout, stderr=stderr)
        with patch.object(tirion_editor, "resolve_tirion_cli", return_value=self.cli_path), \
                patch.object(tirion_editor, "_preflight_local_route", return_value=None), \
                patch.object(tirion_editor, "_execute_tirion", return_value=fake_proc):
            result = tirion_editor.run_tirion_remediation(
                self.task, str(self.root), self.target_file
            )
        self.assertEqual(result["status"], "failed")


class LocalTaskRequestTests(unittest.TestCase):
    """Tests for _local_task_requests result parsing."""

    def test_valid_task_request(self):
        result_json = {
            "usage": {
                "turn": {
                    "provider_requests": [{
                        "lane": "task",
                        "requested_provider": "ollama",
                        "provider_profile": "ollama",
                        "requested_model": "qwen2.5:3b",
                        "response_accepted": True,
                        "settlement": "settled",
                        "input_tokens": 100,
                        "output_tokens": 50,
                    }]
                }
            }
        }
        requests = tirion_editor._local_task_requests(result_json)
        self.assertIsNotNone(requests)
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]["provider"], "ollama")
        self.assertEqual(requests[0]["model"], "qwen2.5:3b")

    def test_no_usage_key_returns_none(self):
        self.assertIsNone(tirion_editor._local_task_requests({}))

    def test_empty_provider_requests_returns_none(self):
        result_json = {"usage": {"turn": {"provider_requests": []}}}
        self.assertIsNone(tirion_editor._local_task_requests(result_json))

    def test_non_task_lane_is_skipped(self):
        result_json = {
            "usage": {
                "turn": {
                    "provider_requests": [
                        {"lane": "memory_extraction", "requested_provider": "ollama",
                         "provider_profile": "ollama", "requested_model": "qwen2.5:3b",
                         "response_accepted": True, "settlement": "settled"},
                        {"lane": "task", "requested_provider": "ollama",
                         "provider_profile": "ollama", "requested_model": "qwen2.5:3b",
                         "response_accepted": True, "settlement": "settled"},
                    ]
                }
            }
        }
        requests = tirion_editor._local_task_requests(result_json)
        self.assertIsNotNone(requests)
        self.assertEqual(len(requests), 1)

    def test_not_settled_returns_none(self):
        result_json = {
            "usage": {
                "turn": {
                    "provider_requests": [{
                        "lane": "task", "requested_provider": "ollama",
                        "provider_profile": "ollama", "requested_model": "qwen2.5:3b",
                        "response_accepted": True, "settlement": "pending",
                    }]
                }
            }
        }
        self.assertIsNone(tirion_editor._local_task_requests(result_json))

    def test_not_response_accepted_returns_none(self):
        result_json = {
            "usage": {
                "turn": {
                    "provider_requests": [{
                        "lane": "task", "requested_provider": "ollama",
                        "provider_profile": "ollama", "requested_model": "qwen2.5:3b",
                        "response_accepted": False, "settlement": "settled",
                    }]
                }
            }
        }
        self.assertIsNone(tirion_editor._local_task_requests(result_json))

    def test_wrong_model_returns_none(self):
        result_json = {
            "usage": {
                "turn": {
                    "provider_requests": [{
                        "lane": "task", "requested_provider": "ollama",
                        "provider_profile": "ollama", "requested_model": "qwen2.5-coder:3b",
                        "response_accepted": True, "settlement": "settled",
                    }]
                }
            }
        }
        self.assertIsNone(tirion_editor._local_task_requests(result_json))

    def test_too_many_task_requests_returns_none(self):
        requests_list = []
        for _ in range(tirion_editor.MAX_MODEL_REQUESTS + 1):
            requests_list.append({
                "lane": "task", "requested_provider": "ollama",
                "provider_profile": "ollama", "requested_model": "qwen2.5:3b",
                "response_accepted": True, "settlement": "settled",
            })
        result_json = {"usage": {"turn": {"provider_requests": requests_list}}}
        self.assertIsNone(tirion_editor._local_task_requests(result_json))

    def test_non_dict_request_returns_none(self):
        result_json = {"usage": {"turn": {"provider_requests": ["not a dict"]}}}
        self.assertIsNone(tirion_editor._local_task_requests(result_json))


class RemediationEdgeCaseTests(unittest.TestCase):
    """Tests for run_bounded_remediation edge and failure paths."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = init_repo(Path(self.temp_dir.name) / "repo")
        self.addCleanup(self.temp_dir.cleanup)

    def decision_payload(self, **overrides):
        payload = {
            "applicable": True,
            "rule_id": "NW001",
            "target_file": "src/sample.py",
            "finding_line": 1,
            "summary": "Reduce the long function below 50 lines.",
            "instructions": "Remove two statements without changing behavior.",
        }
        payload.update(overrides)
        return payload

    def _run_workflow(self, *, omega_result=None, tirion_result=None,
                      tirion_side_effect=None, sonar_side_effect=None,
                      test_result=None, rule_id="NW001", scan_issues=None):
        if omega_result is None:
            omega_result = synthetic_omega_result(self.decision_payload())
        if tirion_result is None:
            tirion_result = synthetic_tirion_result()
        if tirion_side_effect is None:
            def tirion_side_effect(task, workspace, target_file, timeout_seconds):
                Path(workspace, *target_file.split("/")).write_text(
                    SHORT_SOURCE, encoding="utf-8"
                )
                return tirion_result
        if sonar_side_effect is None:
            sonar_side_effect = synthetic_sonar_result
        if test_result is None:
            test_result = fake_test_verification

        calls = {"omega": 0, "tirion": 0, "sonar": 0, "tests": 0}

        def counting_omega(**kwargs):
            calls["omega"] += 1
            return omega_result
        def counting_tirion(**kwargs):
            calls["tirion"] += 1
            return tirion_side_effect(**kwargs)
        def counting_sonar(*args, **kwargs):
            calls["sonar"] += 1
            return sonar_side_effect(*args, **kwargs)
        def counting_tests(*args, **kwargs):
            calls["tests"] += 1
            return test_result(*args, **kwargs)

        original_scan = workflow.scan_repository
        if scan_issues is not None:
            workflow.scan_repository = lambda path: {
                "quality_issues": scan_issues,
                "files": [{"path": "src/sample.py", "language": "Python", "size_bytes": 100}],
                "total_files": 1,
                "language_counts": {},
                "truncated": False,
            }

        try:
            with patch.object(workflow, "run_omega_review", side_effect=counting_omega), \
                    patch.object(workflow, "run_tirion_remediation", side_effect=counting_tirion), \
                    patch.object(workflow, "run_sonarqube_cloud_analysis", side_effect=counting_sonar), \
                    patch.object(workflow, "run_test_verification", side_effect=counting_tests):
                result = workflow.run_bounded_remediation(
                    str(self.root), rule_id,
                    omega_timeout_seconds=1, tirion_timeout_seconds=1, test_timeout_seconds=1,
                )
        finally:
            workflow.scan_repository = original_scan

        return result, calls

    def test_no_matching_finding_rejects_at_finding_selection(self):
        result, calls = self._run_workflow(
            scan_issues=[
                {"rule_id": "NW004", "type": "correctness", "severity": "medium",
                 "file": "src/sample.py", "line": 1, "message": "div by zero",
                 "priority": "high", "priority_score": 70},
            ]
        )
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(result["rejected_stage"], "finding_selection")
        self.assertEqual(calls["omega"], 0)
        self.assertEqual(calls["tirion"], 0)

    def test_not_git_repo_rejects_at_preflight(self):
        non_git = Path(self.temp_dir.name) / "not-a-repo"
        non_git.mkdir()
        result = workflow.run_bounded_remediation(str(non_git))
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(result["rejected_stage"], "preflight")

    def test_omega_status_not_completed_rejects(self):
        omega_result = {
            "status": "failed", "exit_code": 1,
            "session_id": "omega-failed", "duration_ms": 5,
            "output": "Omega crashed",
        }
        result, calls = self._run_workflow(omega_result=omega_result)
        self.assertEqual(result["rejected_stage"], "omega_decision")
        self.assertEqual(calls["tirion"], 0)

    def test_quality_gate_regression_rejects(self):
        call_count = [0]

        def sonar_before_pass_after_fail(repository, expected_revision):
            call_count[0] += 1
            result = synthetic_sonar_result(repository, expected_revision)
            if call_count[0] == 2:
                result["quality_gate_status"] = "FAILED"
            return result

        result, calls = self._run_workflow(
            sonar_side_effect=sonar_before_pass_after_fail
        )
        self.assertEqual(result["rejected_stage"], "sonarqube_after")
        self.assertFalse(result["sonarqube"]["quality_gate_not_regressed"])
        self.assertTrue(result["cleanup"]["branch_preserved"])


if __name__ == "__main__":
    unittest.main()
