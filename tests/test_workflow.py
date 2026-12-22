"""Workflow tests use synthetic agent results, never live agent execution."""

import hashlib
import json
import unittest

from src.agents.evidence import calculate_source_manifest_digest
from src.agents.evidence import validate_omega_evidence
from src.orchestration import workflow
from src.orchestration.workflow import run_quality_workflow


def synthetic_tirion_result(*, status="completed", review_text="Synthetic review."):
    """Build synthetic inline-handoff data; this is not real Tirion evidence."""
    source = "def example():\n    return 1\n"
    manifest = [{
        "path": "src/example.py",
        "sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
        "content": source,
    }]
    evidence = {
        "status": status,
        "session_id": "sess_synthetic001",
        "exit_code": 0 if status == "completed" else 1,
        "started_at": "2026-01-01T00:00:00+00:00",
        "finished_at": "2026-01-01T00:00:01+00:00",
        "duration_ms": 1000,
        "requested_files": ["src/example.py"],
        "source_manifest": manifest,
        "handoff": {
            "transport": "stdin",
            "prompt_option": "--prompt -",
            "manifest_sha256": calculate_source_manifest_digest(manifest),
        },
        "task_request": {
            "lane": "task", "request_count": 1, "provider": "ollama",
            "provider_profile": "ollama", "model": "qwen2.5-coder:3b",
            "response_accepted": True, "settlement": "settled",
            "input_tokens": 10, "output_tokens": 4,
        },
        "review": {"status": "completed", "text": review_text},
    }
    return {
        "status": status,
        "exit_code": evidence["exit_code"],
        "session_id": evidence["session_id"],
        "duration_ms": 1000,
        "started_at": evidence["started_at"],
        "finished_at": evidence["finished_at"],
        "evidence": evidence,
        "source_manifest": manifest,
        "review_text": review_text,
        "task_request": evidence["task_request"],
        "outcome": {"status": status},
        "output": "synthetic Tirion stdout",
        "stdout": "synthetic Tirion stdout",
        "stderr": "synthetic session banner",
        "error": None,
    }


def synthetic_omega_result(review=None):
    """Return a synthetic Omega CLI response for unit tests only."""
    return {
        "status": "completed",
        "exit_code": 0,
        "session_id": "omega-session-001",
        "duration_ms": 20,
        "output": json.dumps(review or {
            "summary": "Synthetic Omega review",
            "files_reviewed": ["src/example.py"],
            "findings": [],
            "recommendations": [],
        }),
    }


def synthetic_sonarqube_result():
    """Synthetic scanner evidence; it is not a real Cloud quality gate."""
    return {
        "status": "completed", "project_key": "nightowl-synthetic",
        "revision": "a" * 40, "exit_code": 0,
        "quality_gate_status": "PASSED",
        "started_at": "2026-01-01T00:00:02+00:00",
        "finished_at": "2026-01-01T00:00:03+00:00", "duration_ms": 1000,
        "work_directory": "synthetic-scanner-artifacts",
        "output": "QUALITY GATE STATUS: PASSED",
    }


class WorkflowEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.scan = {
            "repository": "sample",
            "repository_path": "sample-repo",
            "total_files": 1,
            "files": [{"path": "src/example.py", "language": "Python", "size_bytes": 10}],
            "quality_issues": [],
            "truncated": False,
        }
        self.calls = []
        workflow.scan_repository = lambda path: self.scan
        workflow.generate_quality_report = lambda result: {"scan_summary": {"total_issues": 0}}
        workflow.run_tirion_task = lambda **kwargs: (
            self.calls.append("tirion") or synthetic_tirion_result()
        )
        workflow.run_omega_review = lambda **kwargs: (
            self.calls.append("omega") or synthetic_omega_result()
        )
        workflow.run_sonarqube_cloud_analysis = lambda *args, **kwargs: (
            self.calls.append("sonarqube") or synthetic_sonarqube_result()
        )
        workflow.sonarqube_preflight = lambda *args, **kwargs: {
            "ready": True, "status": "ready",
            "revision": "a" * 40, "project_key": "nightowl-synthetic",
        }

    def tearDown(self):
        from importlib import reload
        reload(workflow)

    def test_success_requires_synthetic_handoff_and_omega_evidence(self):
        result = run_quality_workflow("sample-repo")
        self.assertEqual(result["workflow"]["status"], "completed")
        self.assertEqual(self.calls, ["tirion", "omega", "sonarqube"])
        self.assertEqual(result["tirion_review"]["verified_source_files"], ["src/example.py"])
        self.assertEqual(result["tirion_review"]["verified_read_files"], [])
        self.assertTrue(result["tirion_review"]["source_handoff_evidence"])
        self.assertFalse(result["tirion_review"]["tool_evidence"])
        self.assertEqual(result["tirion_review"]["review_output"], "Synthetic review.")

    def test_workflow_binds_sonar_scan_to_preflight_revision(self):
        captured = {}

        def fake_sonar(*args, **kwargs):
            captured.update(kwargs)
            return synthetic_sonarqube_result()

        workflow.run_sonarqube_cloud_analysis = fake_sonar
        result = run_quality_workflow("sample-repo")
        self.assertEqual(result["workflow"]["status"], "completed")
        self.assertEqual(captured["expected_revision"], "a" * 40)

    def test_workflow_passes_exact_requested_paths_to_adapter(self):
        calls = []

        def fake_tirion(**kwargs):
            calls.append(kwargs)
            return synthetic_tirion_result()

        workflow.run_tirion_task = fake_tirion
        run_quality_workflow("sample-repo")
        self.assertEqual(calls[0]["requested_files"], ["src/example.py"])
        self.assertIn("inline", calls[0]["task"].lower())

    def test_agent_scope_is_bounded_and_omitted_sources_are_reported(self):
        self.scan["files"] = [
            {"path": "src/example.py", "language": "Python", "size_bytes": 10},
            {"path": "src/large.py", "language": "Python", "size_bytes": workflow.MAX_INLINE_SOURCE_BYTES + 1},
            {"path": "tests/test_example.py", "language": "Python", "size_bytes": 20},
        ]
        result = run_quality_workflow("sample-repo")
        self.assertEqual(
            result["agent_review_scope"]["tirion_requested_files"],
            ["src/example.py"],
        )
        self.assertEqual(
            result["agent_review_scope"]["omitted_source_files"],
            ["src/large.py"],
        )
        self.assertEqual(result["tirion_review"]["requested_files"], ["src/example.py"])

    def test_omega_prompt_uses_the_same_bounded_source_scope(self):
        task = workflow.build_review_task(["src/one.py", "src/two.py"])
        self.assertIn("src/one.py, src/two.py", task)
        self.assertNotIn("src/quality/prioritizer.py", task)

    def test_omega_prompt_requires_concrete_findings_and_preserves_schema(self):
        task = workflow.build_review_task()

        for requirement in (
            "Trace relevant boundary inputs through the actual code",
            "consider empty collections",
            "Check division, indexing, lookups",
            "operations that can fail on boundary inputs",
            "concrete correctness defects",
            "triggering input or condition",
            "actual impact",
            "affected repository-relative file path",
            "exact source line number",
            "omit the line number",
            "specific corrective actions",
            "No concrete correctness defect found.",
            "Do not invent defects when the actual code handles a boundary case safely",
            "summary (string)",
            "files_reviewed (array of strings)",
            "findings (array of strings)",
            "recommendations (array of strings)",
        ):
            with self.subTest(requirement=requirement):
                self.assertIn(requirement, task)

        self.assertIn("Do not use tools", task)
        self.assertIn("exactly these four top-level fields", task)
        self.assertIn("Set files_reviewed to exactly the supplied repository-relative paths", task)
        self.assertNotIn("Use the file_read tool", task)

    def test_workflow_passes_verified_source_manifest_inline_to_omega(self):
        captured = {}

        def fake_omega(**kwargs):
            captured.update(kwargs)
            self.calls.append("omega")
            return synthetic_omega_result()

        workflow.run_omega_review = fake_omega
        result = run_quality_workflow("sample-repo")

        self.assertEqual(result["workflow"]["status"], "completed")
        self.assertIn("Repository path: src/example.py", captured["task"])
        self.assertIn("def example():\n    return 1\n", captured["task"])
        self.assertIn("Do not use tools", captured["task"])
        manifest_sha = synthetic_tirion_result()["source_manifest"][0]["sha256"]
        self.assertIn(f"SHA-256: {manifest_sha}", captured["task"])

    def test_failed_omega_skips_json_parsing_and_preserves_runtime_error(self):
        cases = (
            (
                "budget_exhausted",
                "omega-agents: budget_exhausted (Run reached its limit of 4 tool calls in all)\n"
                "omega-agents: session 00000000-0000-0000-0000-000000000001 persisted (revision 6)",
                "budget_exhausted",
            ),
            (
                "timed_out",
                "omega-agents: timed_out (Omega Agents deadline exceeded)\n"
                "omega-agents: session 00000000-0000-0000-0000-000000000002 persisted (revision 5)",
                "timed_out",
            ),
        )
        for label, raw_output, expected_marker in cases:
            with self.subTest(case=label):
                workflow.run_omega_review = lambda _out=raw_output, **kwargs: {
                    "status": "failed",
                    "exit_code": 1,
                    "session_id": "00000000-0000-0000-0000-000000000001",
                    "duration_ms": 1000,
                    "output": _out,
                }
                result = workflow.run_structured_omega_review("synthetic-workspace")
                self.assertEqual(result["status"], "failed")
                self.assertFalse(result["structured"])
                self.assertIsNone(result["review"])
                self.assertIsNone(result["parse_error"])
                self.assertIn(expected_marker, result["error"])
                self.assertNotIn("JSON", result["error"])

                wf_result = run_quality_workflow("sample-repo")
                self.assertEqual(wf_result["workflow"]["status"], "failed")
                self.assertEqual(wf_result["workflow"]["failed_stage"], "omega_code_review")
                self.assertIn(expected_marker, wf_result["evidence_validation"]["error"])

    def test_synthetic_structured_omega_response_keeps_finding_details(self):
        review = {
            "summary": "The average function divides by the number of values.",
            "files_reviewed": ["src/quality/prioritizer.py"],
            "findings": [
                "src/quality/prioritizer.py:2: When values is empty, len(values) is zero and division raises ZeroDivisionError."
            ],
            "recommendations": [
                "Check for an empty input and return a documented result or raise a clear ValueError."
            ],
        }
        workflow.run_omega_review = lambda **kwargs: {
            **synthetic_omega_result(review),
            "output": json.dumps(review),
        }

        result = workflow.run_structured_omega_review("synthetic-workspace")
        evidence, error = validate_omega_evidence({
            "status": result["status"],
            "session_id": result["session_id"],
            "exit_code": result["exit_code"],
            "review": result["review"],
        })

        self.assertTrue(result["structured"])
        self.assertIsNone(error)
        self.assertIsNotNone(evidence)
        self.assertEqual(evidence["review"]["findings"], review["findings"])
        self.assertEqual(evidence["review"]["recommendations"], review["recommendations"])

    def test_synthetic_no_defect_statement_remains_valid(self):
        review = {
            "summary": "No concrete correctness defect was identified.",
            "files_reviewed": ["src/quality/prioritizer.py"],
            "findings": ["No concrete correctness defect found."],
            "recommendations": [],
        }
        workflow.run_omega_review = lambda **kwargs: {
            **synthetic_omega_result(review),
            "output": json.dumps(review),
        }

        result = workflow.run_structured_omega_review("synthetic-workspace")
        evidence, error = validate_omega_evidence({
            "status": result["status"],
            "session_id": result["session_id"],
            "exit_code": result["exit_code"],
            "review": result["review"],
        })

        self.assertTrue(result["structured"])
        self.assertIsNone(error)
        self.assertEqual(
            evidence["review"]["findings"],
            ["No concrete correctness defect found."],
        )

    def test_tirion_hash_mismatch_blocks_omega(self):
        result_data = synthetic_tirion_result()
        result_data["evidence"]["source_manifest"][0]["content"] += "# changed\n"
        workflow.run_tirion_task = lambda **kwargs: result_data
        result = run_quality_workflow("sample-repo")
        self.assertEqual(result["workflow"]["status"], "failed")
        self.assertIn("sha256", result["tirion_review"]["evidence_error"])
        self.assertEqual(self.calls, [])

    def test_missing_review_blocks_omega(self):
        result_data = synthetic_tirion_result(review_text="")
        result_data["evidence"]["review"] = {"status": "missing", "text": ""}
        workflow.run_tirion_task = lambda **kwargs: result_data
        result = run_quality_workflow("sample-repo")
        self.assertEqual(result["workflow"]["status"], "failed")
        self.assertEqual(self.calls, [])

    def test_failed_tirion_execution_blocks_omega(self):
        workflow.run_tirion_task = lambda **kwargs: synthetic_tirion_result(status="failed")
        result = run_quality_workflow("sample-repo")
        self.assertEqual(result["workflow"]["status"], "failed")
        self.assertEqual(result["workflow"]["failed_stage"], "tirion_review")
        self.assertEqual(self.calls, [])

    def test_cancelled_tirion_preserves_process_error_and_validation_failure(self):
        # Synthetic fixture mirrors the persisted real CLI result shape:
        # cancelled outcome, SIGTERM diagnostic and nonzero exit code.
        cancelled = synthetic_tirion_result(status="failed")
        cancelled.update({
            "exit_code": 143,
            "error": "agent error: interrupted by termination signal (SIGTERM)",
            "outcome": {"status": "cancelled"},
        })
        cancelled["evidence"].update({
            "exit_code": 143,
            "status": "failed",
        })
        workflow.run_tirion_task = lambda **kwargs: cancelled

        result = run_quality_workflow("sample-repo")

        self.assertEqual(result["workflow"]["status"], "failed")
        self.assertEqual(result["workflow"]["failed_stage"], "tirion_review")
        self.assertEqual(
            result["tirion_review"]["error"],
            "agent error: interrupted by termination signal (SIGTERM)",
        )
        self.assertEqual(
            result["tirion_review"]["evidence_error"],
            "Tirion status must be completed",
        )
        self.assertEqual(result["tirion_review"]["session_id"], "sess_synthetic001")
        self.assertEqual(result["tirion_review"]["exit_code"], 143)
        self.assertEqual(self.calls, [])

    def test_missing_or_invalid_tirion_evidence_blocks_omega(self):
        for evidence in (None, {"status": "completed"}):
            with self.subTest(evidence=evidence):
                self.calls.clear()
                result_data = synthetic_tirion_result()
                result_data["evidence"] = evidence
                workflow.run_tirion_task = lambda **kwargs: result_data
                result = run_quality_workflow("sample-repo")
                self.assertEqual(result["workflow"]["status"], "failed")
                self.assertEqual(self.calls, [])

    def test_model_read_claims_cannot_substitute_for_source_manifest(self):
        result_data = synthetic_tirion_result()
        result_data["evidence"]["read_operations"] = [{"path": "src/example.py"}]
        workflow.run_tirion_task = lambda **kwargs: result_data
        result = run_quality_workflow("sample-repo")
        self.assertEqual(result["workflow"]["status"], "failed")
        self.assertEqual(result["tirion_review"]["verified_read_files"], [])
        self.assertEqual(self.calls, [])

    def test_omega_missing_or_invalid_evidence_prevents_completion(self):
        for omega in (
            {"status": "completed", "output": ""},
            {**synthetic_omega_result(), "session_id": ""},
        ):
            with self.subTest(omega=omega):
                workflow.run_omega_review = lambda **kwargs: omega
                result = run_quality_workflow("sample-repo")
                self.assertEqual(result["workflow"]["status"], "failed")
                self.assertFalse(result["evidence_validation"]["combined_valid"])

    def test_failed_omega_is_reported_at_omega_stage_before_schema_validation(self):
        failed_omega = {
            "status": "failed",
            "exit_code": 1,
            "session_id": "omega-session-failed",
            "structured": False,
            "review": None,
            "parse_error": "Synthetic Omega process failure.",
            "raw_output": "synthetic Omega stderr",
        }
        workflow.run_structured_omega_review = lambda *args, **kwargs: (
            self.calls.append("omega") or failed_omega
        )

        result = run_quality_workflow("sample-repo")

        self.assertEqual(result["workflow"]["status"], "failed")
        self.assertEqual(result["workflow"]["failed_stage"], "omega_code_review")
        self.assertIn("Synthetic Omega process failure", result["evidence_validation"]["error"])
        self.assertEqual(self.calls, ["tirion", "omega"])

    def test_omega_incomplete_or_unrelated_coverage_prevents_completion(self):
        invalid_paths = (
            [],
            ["src/unrelated.py"],
            ["src/example.py", "src/example.py"],
            ["src/other.py"],
        )
        for paths in invalid_paths:
            with self.subTest(paths=paths):
                self.calls.clear()
                review = {
                    "structured": True,
                    "summary": "Synthetic review",
                    "files_reviewed": paths,
                    "findings": [],
                    "recommendations": [],
                }
                workflow.run_omega_review = lambda **kwargs: (
                    self.calls.append("omega") or synthetic_omega_result(review)
                )
                result = run_quality_workflow("sample-repo")
                self.assertEqual(result["workflow"]["status"], "failed")
                self.assertEqual(result["workflow"]["failed_stage"], "agent_evidence_validation")
                self.assertFalse(result["evidence_validation"]["combined_valid"])
                self.assertEqual(self.calls, ["tirion", "omega"])
                self.assertNotIn("sonarqube", self.calls)

    def test_complete_omega_coverage_allows_next_mandatory_stage(self):
        review = {
            "structured": True,
            "summary": "Synthetic complete review",
            "files_reviewed": ["src/example.py"],
            "findings": [],
            "recommendations": [],
        }
        workflow.run_omega_review = lambda **kwargs: (
            self.calls.append("omega") or synthetic_omega_result(review)
        )
        result = run_quality_workflow("sample-repo")
        self.assertEqual(result["workflow"]["status"], "completed")
        self.assertTrue(result["evidence_validation"]["combined_valid"])

    def test_sonar_gate_is_required_for_workflow_completion(self):
        workflow.run_sonarqube_cloud_analysis = lambda *args, **kwargs: {
            **synthetic_sonarqube_result(),
            "quality_gate_status": "FAILED",
        }
        result = run_quality_workflow("sample-repo")
        self.assertEqual(result["workflow"]["status"], "failed")
        self.assertEqual(result["workflow"]["failed_stage"], "sonarqube_cloud_quality_gate")

    def test_missing_sonar_configuration_blocks_before_agent_execution(self):
        workflow.sonarqube_preflight = lambda *args, **kwargs: {
            "ready": False, "status": "blocked", "error": "synthetic missing config",
        }
        result = run_quality_workflow("sample-repo")
        self.assertEqual(result["workflow"]["failed_stage"], "sonarqube_preflight")
        self.assertEqual(self.calls, [])

    def test_scanner_errors_propagate(self):
        workflow.scan_repository = lambda path: (_ for _ in ()).throw(
            ValueError("Invalid repository")
        )
        with self.assertRaisesRegex(ValueError, "Invalid repository"):
            run_quality_workflow("invalid-repo")


if __name__ == "__main__":
    unittest.main()
