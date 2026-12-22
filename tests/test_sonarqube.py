"""Synthetic SonarQube evidence validator tests; no Cloud scan is run."""

import unittest
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from src.quality.sonarqube import run_sonarqube_cloud_analysis
from src.quality.sonarqube import _resolve_scanner
from src.quality.sonarqube import _scanner_command
from src.quality.sonarqube import _analysis_inputs_clean
from src.quality.sonarqube import validate_sonarqube_evidence


def synthetic_passed_scan():
    return {
        "status": "completed",
        "project_key": "nightowl-synthetic",
        "revision": "a" * 40,
        "exit_code": 0,
        "quality_gate_status": "PASSED",
        "started_at": "2026-12-20T12:00:00+00:00",
        "finished_at": "2026-12-20T12:00:01+00:00",
        "duration_ms": 1000,
        "work_directory": "synthetic-scanner-artifacts",
        "output": "INFO: QUALITY GATE STATUS: PASSED",
    }


class SonarEvidenceTests(unittest.TestCase):
    def run_mock_scan(self, *, revisions, cleanliness):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        (root / ".sonarcloud.properties").write_text("sonar.sources=src\n", encoding="utf-8")
        env = {
            "SONAR_TOKEN": "synthetic-token-never-logged",
            "SONAR_ORGANIZATION": "nightowl-org",
            "SONAR_PROJECT_KEY": "nightowl-project",
            "SONAR_SCANNER": sys.executable,
        }
        completed = subprocess.CompletedProcess(
            ["sonar-scanner"], 0, "QUALITY GATE STATUS: PASSED", ""
        )
        with patch.dict("os.environ", env, clear=False), \
                patch("src.quality.sonarqube.sonarqube_preflight", return_value={
                    "ready": True, "revision": "a" * 40, "project_key": "nightowl-project",
                }), \
                patch("src.quality.sonarqube._git_revision", side_effect=revisions), \
                patch("src.quality.sonarqube._analysis_inputs_clean", side_effect=cleanliness), \
                patch("src.quality.sonarqube.subprocess.run", return_value=completed) as scanner:
            result = run_sonarqube_cloud_analysis(str(root), expected_revision="a" * 40)
        return result, scanner

    def test_valid_synthetic_quality_gate_evidence(self):
        evidence, error = validate_sonarqube_evidence(synthetic_passed_scan())
        self.assertIsNone(error)
        self.assertEqual(evidence["quality_gate_status"], "PASSED")

    def test_nonzero_exit_or_failed_gate_is_rejected(self):
        for changes in (
            {"exit_code": 1},
            {"quality_gate_status": "FAILED"},
            {"output": "analysis complete"},
        ):
            with self.subTest(changes=changes):
                evidence, error = validate_sonarqube_evidence(
                    {**synthetic_passed_scan(), **changes}
                )
                self.assertIsNone(evidence)
                self.assertIsNotNone(error)

    def test_malformed_revision_and_missing_fields_are_rejected(self):
        for candidate in (
            {**synthetic_passed_scan(), "revision": "not-a-commit"},
            {key: value for key, value in synthetic_passed_scan().items()
             if key != "project_key"},
        ):
            evidence, error = validate_sonarqube_evidence(candidate)
            self.assertIsNone(evidence)
            self.assertIsNotNone(error)

    def test_missing_configuration_blocks_before_scanner_execution(self):
        with patch.dict("os.environ", {
            "SONAR_TOKEN": "", "SONAR_ORGANIZATION": "", "SONAR_PROJECT_KEY": "",
        }, clear=False):
            result = run_sonarqube_cloud_analysis(".")
        self.assertEqual(result["status"], "blocked")
        self.assertIsNone(result["exit_code"])

    def test_cleanliness_command_includes_root_gitignore(self):
        result = subprocess.CompletedProcess(
            ["git"], 0, " M .gitignore\n", ""
        )
        with patch("src.quality.sonarqube.subprocess.run", return_value=result) as git:
            clean, error = _analysis_inputs_clean(Path("."))
        self.assertFalse(clean)
        self.assertIn("modified", error)
        self.assertIn(".gitignore", git.call_args.args[0])

    def test_missing_root_gitignore_fails_closed(self):
        with tempfile.TemporaryDirectory() as temporary, \
                patch("src.quality.sonarqube.subprocess.run") as git:
            clean, error = _analysis_inputs_clean(Path(temporary))
        self.assertFalse(clean)
        self.assertIn(".gitignore is missing", error)
        git.assert_not_called()

    def test_revision_change_before_scan_blocks_scanner_launch(self):
        result, scanner = self.run_mock_scan(
            revisions=[("b" * 40, None)], cleanliness=[(True, None)]
        )
        self.assertEqual(result["status"], "revision_mismatch")
        scanner.assert_not_called()

    def test_revision_change_during_scan_rejects_passed_gate(self):
        result, scanner = self.run_mock_scan(
            revisions=[("a" * 40, None), ("b" * 40, None)],
            cleanliness=[(True, None), (True, None)],
        )
        scanner.assert_called_once()
        self.assertEqual(result["status"], "revision_mismatch")
        self.assertNotEqual(result["status"], "completed")

    def test_dirty_gitignore_before_scan_blocks_scanner_launch(self):
        result, scanner = self.run_mock_scan(
            revisions=[("a" * 40, None)],
            cleanliness=[(False, "Tracked or untracked analysis inputs are modified: .gitignore")],
        )
        self.assertEqual(result["status"], "dirty_inputs")
        scanner.assert_not_called()

    def test_gitignore_change_during_scan_rejects_passed_gate(self):
        result, scanner = self.run_mock_scan(
            revisions=[("a" * 40, None), ("a" * 40, None)],
            cleanliness=[(True, None), (False, "Tracked or untracked analysis inputs are modified: .gitignore")],
        )
        scanner.assert_called_once()
        self.assertEqual(result["status"], "dirty_inputs")

    def test_unchanged_revision_and_clean_inputs_accept_explicit_passed_gate(self):
        result, scanner = self.run_mock_scan(
            revisions=[("a" * 40, None), ("a" * 40, None)],
            cleanliness=[(True, None), (True, None)],
        )
        scanner.assert_called_once()
        evidence, error = validate_sonarqube_evidence(result)
        self.assertIsNone(error)
        self.assertEqual(evidence["revision"], "a" * 40)
        self.assertEqual(evidence["quality_gate_status"], "PASSED")

    def test_byte_stream_timeout_returns_redacted_failure_evidence(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        (root / ".sonarcloud.properties").write_text("sonar.sources=src\n", encoding="utf-8")
        token = "synthetic-timeout-token"
        timeout = subprocess.TimeoutExpired(
            ["sonar-scanner"], 1,
            output=b"scanner diagnostic", stderr=f"token={token}".encode("utf-8"),
        )
        with patch.dict("os.environ", {
            "SONAR_TOKEN": token,
            "SONAR_ORGANIZATION": "nightowl-org",
            "SONAR_PROJECT_KEY": "nightowl-project",
            "SONAR_SCANNER": sys.executable,
        }, clear=False), \
                patch("src.quality.sonarqube.sonarqube_preflight", return_value={
                    "ready": True, "revision": "a" * 40, "project_key": "nightowl-project",
                }), \
                patch("src.quality.sonarqube._git_revision", return_value=("a" * 40, None)), \
                patch("src.quality.sonarqube._analysis_inputs_clean", return_value=(True, None)), \
                patch("src.quality.sonarqube.subprocess.run", side_effect=timeout):
            result = run_sonarqube_cloud_analysis(str(root), expected_revision="a" * 40)

        self.assertEqual(result["status"], "timed_out")
        self.assertIn("scanner diagnostic", result["output"])
        self.assertIn("[REDACTED]", result["output"])
        self.assertNotIn(token, result["output"])

    def test_windows_quoted_scanner_path_is_normalized_for_batch_launch(self):
        command = _scanner_command(
            r'"C:\Program Files\Sonar\sonar-scanner.bat"',
            ["-Dsonar.projectKey=nightowl-project"],
            windows=True,
        )
        self.assertEqual(command[:4], ["cmd.exe", "/d", "/c", "call"])
        self.assertEqual(command[4], r"C:\Program Files\Sonar\sonar-scanner.bat")
        self.assertIn("-Dsonar.projectKey=nightowl-project", command)
        self.assertFalse(any('"' in part for part in command))
        with self.assertRaisesRegex(ValueError, "shell"):
            _scanner_command(r'"C:\Tools\scan"ner.bat"', [], windows=True)

    def test_resolve_scanner_normalizes_surrounding_quotes(self):
        with tempfile.TemporaryDirectory() as temporary:
            scanner = Path(temporary) / "sonar-scanner.bat"
            scanner.write_text("@echo off\n", encoding="utf-8")
            with patch.dict("os.environ", {"SONAR_SCANNER": f'"{scanner}"'}, clear=False):
                self.assertEqual(_resolve_scanner(), str(scanner.resolve()))
            with patch.dict(
                "os.environ",
                {"SONAR_SCANNER": f'"{scanner}" & calc.exe"'},
                clear=False,
            ):
                self.assertIsNone(_resolve_scanner())

    def test_windows_batch_scanner_is_quoted_and_shell_syntax_is_rejected(self):
        command = _scanner_command(
            r"C:\Program Files\Sonar\sonar-scanner.bat",
            ["-Dsonar.projectKey=nightowl-project"], windows=True,
        )
        self.assertEqual(command[:4], ["cmd.exe", "/d", "/c", "call"])
        self.assertEqual(command[4], r"C:\Program Files\Sonar\sonar-scanner.bat")
        self.assertIn("-Dsonar.projectKey=nightowl-project", command)
        for scanner, args in (
            (r"C:\Tools\scanner.bat & calc.exe", []),
            (r"C:\Tools\scanner.bat", ["-Dsonar.projectKey=good&calc"]),
        ):
            with self.subTest(scanner=scanner, args=args):
                with self.assertRaisesRegex(ValueError, "shell"):
                    _scanner_command(scanner, args, windows=True)


if __name__ == "__main__":
    unittest.main()
