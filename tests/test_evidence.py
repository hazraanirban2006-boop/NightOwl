"""Schema unit tests use synthetic evidence, never real agent execution."""

import copy
import hashlib
import unittest

from src.agents.evidence import (
    calculate_source_manifest_digest,
    validate_agent_evidence,
    validate_omega_evidence,
    validate_tirion_evidence,
)


def synthetic_tirion():
    """Return a synthetic inline handoff fixture for schema tests only."""
    source = "def example():\n    return 1\n"
    manifest = [{
        "path": "src/example.py",
        "sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
        "content": source,
    }]
    return {
        "status": "completed",
        "session_id": "tirion-session-001",
        "exit_code": 0,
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
            "lane": "task",
            "request_count": 1,
            "provider": "ollama",
            "provider_profile": "ollama",
            "model": "qwen2.5-coder:3b",
            "response_accepted": True,
            "settlement": "settled",
            "input_tokens": 20,
            "output_tokens": 5,
        },
        "review": {"status": "completed", "text": "Synthetic review fixture."},
    }


def synthetic_omega():
    """Return synthetic structured Omega evidence for schema tests only."""
    return {
        "status": "completed",
        "session_id": "omega-session-001",
        "exit_code": 0,
        "review": {
            "structured": True,
            "summary": "Synthetic Omega review fixture.",
            "files_reviewed": ["src/example.py"],
            "findings": [],
            "recommendations": [],
        },
    }


class EvidenceSchemaTests(unittest.TestCase):
    def assert_rejected(self, validator, value, message=None, **kwargs):
        result, error = validator(value, **kwargs)
        self.assertIsNone(result)
        self.assertTrue(error)
        if message:
            self.assertIn(message, error)

    def test_valid_synthetic_inline_and_omega_records(self):
        tirion, tirion_error = validate_tirion_evidence(
            synthetic_tirion(), expected_files=["src/example.py"]
        )
        omega, omega_error = validate_omega_evidence(synthetic_omega())
        self.assertIsNone(tirion_error)
        self.assertIsNone(omega_error)
        self.assertEqual(tirion["source_manifest"][0]["path"], "src/example.py")
        self.assertNotIn("read_operations", tirion)
        combined, error = validate_agent_evidence(
            {"tirion_evidence": synthetic_tirion(), "omega_evidence": synthetic_omega()},
            expected_tirion_files=["src/example.py"],
        )
        self.assertIsNone(error)
        self.assertIsNotNone(combined)

    def test_missing_fields_and_wrong_types(self):
        value = synthetic_tirion()
        value.pop("handoff")
        self.assert_rejected(validate_tirion_evidence, value, "missing required")
        value = synthetic_tirion()
        value["duration_ms"] = True
        self.assert_rejected(validate_tirion_evidence, value, "duration_ms")
        value = synthetic_tirion()
        value["source_manifest"] = "src/example.py"
        self.assert_rejected(validate_tirion_evidence, value, "nonempty list")

    def test_invalid_session_and_execution_status(self):
        for session_id in ("", "short", "bad session id"):
            value = synthetic_tirion()
            value["session_id"] = session_id
            self.assert_rejected(validate_tirion_evidence, value, "session_id")
        value = synthetic_tirion()
        value["status"] = "failed"
        self.assert_rejected(validate_tirion_evidence, value, "completed")
        value = synthetic_tirion()
        value["exit_code"] = 1
        self.assert_rejected(validate_tirion_evidence, value, "exit_code")

    def test_invalid_and_duplicate_requested_paths(self):
        for path in ("../secret.py", "/root/a.py", "C:/a.py", "src\\a.py"):
            value = synthetic_tirion()
            value["requested_files"] = [path]
            value["source_manifest"][0]["path"] = path
            value["handoff"]["manifest_sha256"] = calculate_source_manifest_digest(
                value["source_manifest"]
            )
            self.assert_rejected(validate_tirion_evidence, value, "relative path")
        value = synthetic_tirion()
        value["requested_files"] = ["src/example.py", "src/example.py"]
        self.assert_rejected(validate_tirion_evidence, value, "duplicate")

    def test_missing_or_mismatched_requested_file_coverage(self):
        value = synthetic_tirion()
        value["requested_files"] = ["src/a.py", "src/b.py"]
        self.assert_rejected(validate_tirion_evidence, value, "do not exactly match")
        self.assert_rejected(
            validate_tirion_evidence,
            synthetic_tirion(),
            "workflow's requested files",
            expected_files=["src/other.py"],
        )

    def test_source_content_hash_mismatch_is_rejected(self):
        value = synthetic_tirion()
        value["source_manifest"][0]["content"] += "# altered\n"
        self.assert_rejected(validate_tirion_evidence, value, "does not match")

    def test_source_manifest_duplicate_and_malformed_entries_are_rejected(self):
        value = synthetic_tirion()
        value["source_manifest"].append(copy.deepcopy(value["source_manifest"][0]))
        self.assert_rejected(validate_tirion_evidence, value, "duplicate paths")
        value = synthetic_tirion()
        value["source_manifest"][0].pop("content")
        self.assert_rejected(validate_tirion_evidence, value, "missing required")

    def test_handoff_must_be_stdin_and_match_manifest(self):
        value = synthetic_tirion()
        value["handoff"]["transport"] = "workspace_tool"
        self.assert_rejected(validate_tirion_evidence, value, "stdin")
        value = synthetic_tirion()
        value["handoff"]["manifest_sha256"] = "0" * 64
        self.assert_rejected(validate_tirion_evidence, value, "digest")

    def test_task_request_requires_single_accepted_local_request(self):
        for change, message in (
            ({"request_count": 2}, "exactly one"),
            ({"response_accepted": False}, "not accepted"),
            ({"provider": "openai"}, "local Ollama"),
            ({"model": "different-model"}, "local Ollama"),
            ({"input_tokens": None}, "input_tokens"),
        ):
            with self.subTest(change=change):
                value = synthetic_tirion()
                value["task_request"].update(change)
                self.assert_rejected(validate_tirion_evidence, value, message)

    def test_missing_or_malformed_review_is_rejected(self):
        value = synthetic_tirion()
        value["review"] = {"status": "completed", "text": "  "}
        self.assert_rejected(validate_tirion_evidence, value, "nonempty string")
        value = synthetic_tirion()
        value["review"]["status"] = "missing"
        self.assert_rejected(validate_tirion_evidence, value, "review status")
        value = synthetic_tirion()
        value["review"]["files_reviewed"] = ["src/example.py"]
        self.assert_rejected(validate_tirion_evidence, value, "unsupported fields")

    def test_timestamps_must_be_valid_ordered_and_timezone_aware(self):
        value = synthetic_tirion()
        value["finished_at"] = "2025-12-31T23:59:59+00:00"
        self.assert_rejected(validate_tirion_evidence, value, "precedes")
        value = synthetic_tirion()
        value["started_at"] = "2026-01-01T00:00:00"
        self.assert_rejected(validate_tirion_evidence, value, "timezone")

    def test_omega_validation_remains_strict(self):
        for field, invalid in (("session_id", ""), ("status", "failed"), ("exit_code", True)):
            value = synthetic_omega()
            value[field] = invalid
            self.assert_rejected(validate_omega_evidence, value)
        value = synthetic_omega()
        value["review"]["structured"] = False
        self.assert_rejected(validate_omega_evidence, value, "structured")

    def test_omega_files_reviewed_must_exactly_cover_requested_files(self):
        requested = ["src/example.py", "src/other.py"]
        cases = (
            ([], "missing requested paths"),
            (["src/example.py"], "src/other.py"),
            (["src/unrelated.py"], "unrequested paths"),
            (["src/example.py", "src/example.py", "src/other.py"], "duplicate paths"),
        )
        for paths, message in cases:
            with self.subTest(paths=paths):
                value = synthetic_omega()
                value["review"]["files_reviewed"] = paths
                self.assert_rejected(
                    validate_omega_evidence, value, message, expected_files=requested
                )

        value = synthetic_omega()
        value["review"]["files_reviewed"] = ["src/other.py", "src/example.py"]
        evidence, error = validate_omega_evidence(value, expected_files=requested)
        self.assertIsNone(error)
        self.assertIsNotNone(evidence)

    def test_combined_validation_requires_omega_coverage_of_tirion_request(self):
        event = {
            "tirion_evidence": synthetic_tirion(),
            "omega_evidence": synthetic_omega(),
        }
        event["omega_evidence"]["review"]["files_reviewed"] = []
        self.assert_rejected(validate_agent_evidence, event, "missing requested paths")

    def test_combined_evidence_rejects_missing_or_invalid_agent_evidence(self):
        self.assert_rejected(validate_agent_evidence, {"tirion_evidence": synthetic_tirion()})
        self.assert_rejected(validate_agent_evidence, {"omega_evidence": synthetic_omega()})
        value = {"tirion_evidence": synthetic_tirion(), "omega_evidence": synthetic_omega()}
        value["omega_evidence"]["session_id"] = None
        self.assert_rejected(validate_agent_evidence, value, "Omega session_id")
        value = {"tirion_evidence": synthetic_tirion(), "omega_evidence": synthetic_omega()}
        value["tirion_evidence"]["source_manifest"][0]["sha256"] = "f" * 64
        self.assert_rejected(validate_agent_evidence, value, "does not match")


if __name__ == "__main__":
    unittest.main()
