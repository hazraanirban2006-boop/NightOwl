"""Standard-library tests for synthetic inline Tirion monitoring evidence."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.agents.evidence import calculate_source_manifest_digest
from src.monitoring import engine


def synthetic_workflow():
    source = "def example():\n    return 'inline'\n"
    manifest = [{
        "path": "src/example.py",
        "sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
        "content": source,
    }]
    tirion_evidence = {
        "status": "completed", "session_id": "tirion-session-123",
        "exit_code": 0, "started_at": "2026-12-19T09:59:58+00:00",
        "finished_at": "2026-12-19T09:59:59+00:00", "duration_ms": 900,
        "requested_files": ["src/example.py"], "source_manifest": manifest,
        "handoff": {
            "transport": "stdin", "prompt_option": "--prompt -",
            "manifest_sha256": calculate_source_manifest_digest(manifest),
        },
        "task_request": {
            "lane": "task", "request_count": 1, "provider": "ollama",
            "provider_profile": "ollama", "model": "qwen2.5-coder:3b",
            "response_accepted": True, "settlement": "settled",
            "input_tokens": 20, "output_tokens": 5,
        },
        "review": {"status": "completed", "text": "Synthetic review."},
    }
    omega_review = {
        "structured": True, "summary": "Synthetic Omega review.",
        "files_reviewed": ["src/example.py"], "findings": [],
        "recommendations": [],
    }
    sonarqube = {
        "status": "completed", "project_key": "nightowl-synthetic",
        "revision": "a" * 40, "exit_code": 0,
        "quality_gate_status": "PASSED",
        "started_at": "2026-12-19T10:00:00+00:00",
        "finished_at": "2026-12-19T10:00:01+00:00", "duration_ms": 1000,
        "work_directory": "synthetic-scanner-artifacts",
        "output": "QUALITY GATE STATUS: PASSED",
    }
    return {
        "workflow": {"status": "completed"}, "scan_summary": {"total_issues": 0},
        "sonarqube": sonarqube,
        "tirion_review": {
            "status": "completed", "session_id": "tirion-session-123",
            "exit_code": 0, "structured": False, "tool_evidence": False,
            "source_handoff_evidence": True,
            "requested_files": ["src/example.py"],
            "verified_source_files": ["src/example.py"],
            "verified_read_files": [], "reviewed_files": [],
            "missing_files": [], "source_manifest": manifest,
            "evidence": tirion_evidence, "review_output": "Synthetic review.",
        },
        "omega_review": {
            "status": "completed", "session_id": "omega-session-123",
            "exit_code": 0, "structured": True, "review": omega_review,
        },
    }


class InlineEvidenceMonitoringTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.repository = Path(self.temp_dir.name) / "repo"
        (self.repository / "src").mkdir(parents=True)
        (self.repository / "src/example.py").write_text("print('repo')", encoding="utf-8")

    def tearDown(self):
        self.temp_dir.cleanup()

    def run_monitor_with(self, result):
        monitor = engine.ContinuousMonitor(str(self.repository))
        with patch.object(engine, "run_quality_workflow", return_value=result):
            return monitor, monitor.run_cycle()

    def failed_omega_event(self, raw_output=None, *, include_raw_output=True):
        result = synthetic_workflow()
        result["workflow"] = {
            "status": "failed", "failed_stage": "omega_code_review",
        }
        omega = result["omega_review"]
        omega.update({
            "status": "failed",
            "session_id": "omega-session-failed",
            "exit_code": 1,
            "duration_ms": 185066,
            "structured": False,
            "review": None,
            "parse_error": "No valid structured JSON review was found.",
        })
        if include_raw_output:
            omega["raw_output"] = raw_output
        monitor = engine.ContinuousMonitor(str(self.repository))
        with patch.object(engine, "run_quality_workflow", return_value=result):
            with self.assertRaisesRegex(RuntimeError, "failed at omega_code_review"):
                monitor.run_cycle()
        return json.loads(monitor.log_path.read_text(encoding="utf-8").splitlines()[-1])

    def test_failed_omega_raw_output_is_captured_with_session_diagnostics(self):
        output = "Omega stderr: failed to produce structured review."
        event = self.failed_omega_event(output)

        self.assertEqual(event["omega_raw_output"], output)
        self.assertTrue(event["omega_raw_output_present"])
        self.assertFalse(event["omega_raw_output_truncated"])
        self.assertEqual(event["omega_session_id"], "omega-session-failed")
        self.assertEqual(event["omega_status"], "failed")
        self.assertEqual(event["omega_exit_code"], 1)
        self.assertEqual(event["omega_duration_ms"], 185066)

    def test_failed_omega_raw_output_redacts_environment_and_inline_secrets(self):
        sonar_token = "synthetic-sonar-secret-token"
        api_secret = "synthetic-omega-api-secret"
        output = f"SONAR_TOKEN={sonar_token}; api_key={api_secret}"
        with patch.dict("os.environ", {
            "SONAR_TOKEN": sonar_token,
            "OMEGA_API_KEY": api_secret,
        }, clear=False):
            event = self.failed_omega_event(output)

        self.assertNotIn(sonar_token, event["omega_raw_output"])
        self.assertNotIn(api_secret, event["omega_raw_output"])
        self.assertEqual(event["omega_raw_output"].count("[REDACTED]"), 2)

    def test_failed_omega_raw_output_is_byte_bounded_and_marks_truncation(self):
        output = "x" * (engine.MAX_OMEGA_DIAGNOSTIC_BYTES + 10) + "TAIL"
        event = self.failed_omega_event(output)

        self.assertLessEqual(
            len(event["omega_raw_output"].encode("utf-8")),
            engine.MAX_OMEGA_DIAGNOSTIC_BYTES,
        )
        self.assertTrue(event["omega_raw_output_truncated"])
        self.assertTrue(event["omega_raw_output"].endswith("TAIL"))

    def test_missing_failed_omega_output_is_marked_absent(self):
        event = self.failed_omega_event(include_raw_output=False)

        self.assertEqual(event["omega_raw_output"], "")
        self.assertFalse(event["omega_raw_output_present"])
        self.assertFalse(event["omega_raw_output_truncated"])

    def test_valid_handoff_completes_without_claiming_workspace_reads(self):
        monitor, event = self.run_monitor_with(synthetic_workflow())
        self.assertEqual(event["status"], "completed")
        self.assertTrue(event["tirion_source_handoff_evidence"])
        self.assertFalse(event["tirion_tool_evidence"])
        self.assertEqual(event["tirion_verified_read_files"], [])
        self.assertEqual(event["tirion_verified_source_files"], ["src/example.py"])
        self.assertEqual(monitor.state["completed_cycles"], 1)

    def test_invalid_tirion_handoffs_fail_closed(self):
        mutations = {
            "missing manifest": lambda r: r["tirion_review"]["evidence"].update(
                {"source_manifest": []}),
            "hash mismatch": lambda r: r["tirion_review"]["evidence"][
                "source_manifest"][0].update({"content": "tampered"}),
            "missing review": lambda r: r["tirion_review"]["evidence"].update(
                {"review": {"status": "completed", "text": " "}}),
            "timeout": lambda r: r["tirion_review"].update(
                {"status": "timed_out", "exit_code": None}),
            "nonzero exit": lambda r: r["tirion_review"].update({"exit_code": 2}),
        }
        for label, mutate in mutations.items():
            with self.subTest(label=label):
                result = synthetic_workflow()
                mutate(result)
                monitor = engine.ContinuousMonitor(str(self.repository))
                with patch.object(engine, "run_quality_workflow", return_value=result):
                    with self.assertRaises(RuntimeError):
                        monitor.run_cycle()
                self.assertEqual(monitor.state["completed_cycles"], 0)
                self.assertFalse(monitor.state_path.exists())
                failed = [json.loads(line) for line in monitor.log_path.read_text(
                    encoding="utf-8").splitlines()][-1]
                self.assertEqual(failed["status"], "failed")
                self.assertFalse(failed["tirion_tool_evidence"])
                self.assertEqual(failed["tirion_verified_read_files"], [])

    def test_omega_evidence_remains_required(self):
        result = synthetic_workflow()
        result["omega_review"]["review"] = {"structured": False}
        monitor = engine.ContinuousMonitor(str(self.repository))
        with patch.object(engine, "run_quality_workflow", return_value=result):
            with self.assertRaises(RuntimeError):
                monitor.run_cycle()
        self.assertEqual(monitor.state["completed_cycles"], 0)

    def test_sonarqube_gate_is_required_for_monitor_success(self):
        result = synthetic_workflow()
        result.pop("sonarqube")
        monitor = engine.ContinuousMonitor(str(self.repository))
        with patch.object(engine, "run_quality_workflow", return_value=result):
            with self.assertRaises(RuntimeError):
                monitor.run_cycle()
        self.assertEqual(monitor.state["completed_cycles"], 0)

    def test_early_workflow_failure_is_reported_before_missing_sonar_evidence(self):
        result = {
            "workflow": {"status": "failed", "failed_stage": "tirion_review"},
            "tirion_review": {
                "status": "timed_out",
                "error": "Tirion exceeded the bounded process timeout.",
            },
            "omega_review": {},
            "sonarqube_preflight": {"ready": True},
        }
        monitor = engine.ContinuousMonitor(str(self.repository))
        with patch.object(engine, "run_quality_workflow", return_value=result), \
                patch.object(engine, "validate_monitoring_evidence") as validate:
            with self.assertRaisesRegex(RuntimeError, "failed at tirion_review") as raised:
                monitor.run_cycle()

        validate.assert_not_called()
        self.assertIn("Tirion exceeded the bounded process timeout", str(raised.exception))
        self.assertEqual(monitor.state["completed_cycles"], 0)
        self.assertFalse(monitor.state_path.exists())
        failed = json.loads(monitor.log_path.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["workflow_failed_stage"], "tirion_review")
        self.assertEqual(
            failed["workflow_failure_details"]["tirion_error"],
            "Tirion exceeded the bounded process timeout.",
        )
        self.assertNotIn("SonarQube evidence must be an object", failed["error"])

    def test_bounded_monitor_run_propagates_failed_cycle_to_caller(self):
        result = {
            "workflow": {"status": "failed", "failed_stage": "omega_code_review"},
            "omega_review": {
                "status": "failed",
                "parse_error": "Synthetic Omega process failure.",
            },
            "tirion_review": {"status": "completed"},
        }
        monitor = engine.ContinuousMonitor(str(self.repository), max_cycles=1)
        with patch.object(engine, "run_quality_workflow", return_value=result):
            with self.assertRaisesRegex(RuntimeError, "failed at omega_code_review"):
                monitor.run()

        failed = json.loads(monitor.log_path.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["workflow_failed_stage"], "omega_code_review")
        self.assertIn("Synthetic Omega process failure", failed["error"])
        self.assertEqual(monitor.state["completed_cycles"], 0)

    def test_failed_omega_runtime_error_is_preserved_without_parse_error(self):
        result = {
            "workflow": {"status": "failed", "failed_stage": "omega_code_review"},
            "omega_review": {
                "status": "failed",
                "exit_code": 1,
                "error": "omega-agents: budget_exhausted (tool call limit reached)",
                "parse_error": None,
                "raw_output": "omega-agents: budget_exhausted (tool call limit reached)",
            },
            "tirion_review": {"status": "completed"},
        }
        monitor = engine.ContinuousMonitor(str(self.repository), max_cycles=1)
        with patch.object(engine, "run_quality_workflow", return_value=result):
            with self.assertRaisesRegex(RuntimeError, "budget_exhausted"):
                monitor.run()

        failed = json.loads(monitor.log_path.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(failed["workflow_failure_details"]["omega_error"], result["omega_review"]["error"])
        self.assertNotIn("omega_parse_error", failed["workflow_failure_details"])
        self.assertEqual(failed["omega_error"], result["omega_review"]["error"])
        self.assertIsNone(failed["omega_parse_error"])

    def test_recovery_rejects_legacy_event_and_deduplicates_valid_cycle(self):
        monitor = engine.ContinuousMonitor(str(self.repository))
        legacy = {
            "status": "completed", "cycle_id": "legacy",
            "repository_hash": "a" * 64,
            "cycle_finished_at": "2026-12-19T12:00:00+00:00",
            "omega_status": "completed", "omega_structured": True,
        }
        monitor.record_event(legacy)
        self.assertEqual(monitor.recover_state_from_events(), 0)

        result = synthetic_workflow()
        with patch.object(engine, "run_quality_workflow", return_value=result):
            monitor.run_cycle()
        events = monitor.log_path.read_text(encoding="utf-8").splitlines()
        completed = next(json.loads(line) for line in events
                         if json.loads(line).get("status") == "completed")
        with monitor.log_path.open("a", encoding="utf-8") as log_file:
            log_file.write(json.dumps(completed) + "\n")
        monitor.state_path.unlink()
        restarted = engine.ContinuousMonitor(str(self.repository))
        self.assertEqual(restarted.recover_state_from_events(), 1)
        self.assertEqual(restarted.recover_state_from_events(), 0)
        self.assertEqual(restarted.state["completed_cycles"], 1)


if __name__ == "__main__":
    unittest.main()
