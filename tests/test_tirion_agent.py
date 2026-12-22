"""Tirion adapter unit tests use mocked CLI results, never live sessions."""

import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.agents import tirion_agent


SYNTHETIC_LOCAL_CONFIG = '''# provider = ollama (resolved; synthetic test config)
[provider_profiles.ollama]
default_utility_base_model = "qwen2.5-coder:3b"
[roles]
'''


def synthetic_cli_payload(*, review="No clear issue was found.", status="completed"):
    """Synthetic result-json fixture; it is not real Tirion audit evidence."""
    return {
        "schema_version": 1,
        "session_id": "sess_synthetic001",
        "outcome": {"status": status},
        "final_text": review,
        "provider": "ollama",
        "configured_model": "qwen2.5-coder:3b",
        "tools": {"calls": 0, "successes": 0, "errors": 0, "denials": 0},
        "usage": {
            "turn": {
                "provider_requests": [{
                    "lane": "task",
                    "requested_provider": "ollama",
                    "provider_profile": "ollama",
                    "requested_model": "qwen2.5-coder:3b",
                    "response_accepted": True,
                    "settlement": "settled",
                    "input_tokens": 31,
                    "output_tokens": 7,
                }],
            },
        },
    }


class TirionAgentTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.addCleanup(self.temp_dir.cleanup)
        self.real_resolver = tirion_agent.resolve_tirion_cli
        resolver = patch.object(
            tirion_agent, "resolve_tirion_cli",
            return_value=str(self.root / "tirion.exe"),
        )
        resolver.start()
        self.resolver_patch = resolver
        self.addCleanup(resolver.stop)

    def make_source(self, content="def example():\n    return 1\n"):
        source = self.root / "src" / "example.py"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(content.encode("utf-8"))
        return source

    def mock_completed_process(self, payload, *, returncode=0, stderr=b""):
        stdout = json.dumps(payload).encode("utf-8") if isinstance(payload, dict) else payload
        observed = {}

        def run(command, **kwargs):
            if command[-2:] == ["config", "dump"]:
                return subprocess.CompletedProcess(
                    command, 0, SYNTHETIC_LOCAL_CONFIG.encode("utf-8"), b""
                )
            observed["command"] = command
            observed.update(kwargs)
            return subprocess.CompletedProcess(command, returncode, stdout, stderr)

        mocked = patch.object(tirion_agent.subprocess, "run", run)
        mocked.start()
        self.addCleanup(mocked.stop)
        return observed

    def test_extract_result_json_and_invalid_output(self):
        output = 'tirion: session sess_synthetic001\n{"schema_version":1,"session_id":"sess_synthetic001"}'
        self.assertEqual(
            tirion_agent.extract_result_json(output)["session_id"],
            "sess_synthetic001",
        )
        self.assertIsNone(tirion_agent.extract_result_json("not result JSON"))

    def test_build_command_uses_bounded_ask_stdin_and_denies_tools(self):
        command = tirion_agent.build_tirion_command(120, str(self.root / "tirion.exe"))
        self.assertEqual(command[0], str(self.root / "tirion.exe"))
        self.assertEqual(command[command.index("--mode") + 1], "ask")
        self.assertEqual(command[command.index("--prompt") + 1], "-")
        self.assertEqual(command[command.index("--deny-tool") + 1], "*")
        self.assertNotIn("--allow-tool", command)
        self.assertEqual(command[command.index("--max-model-requests") + 1], "1")
        self.assertIn("--no-subagents", command)
        self.assertEqual(command[command.index("--max-output-tokens") + 1], "768")
        self.assertEqual(command[command.index("--timeout") + 1], "120")

    def test_portable_tirion_discovery_uses_localappdata_install(self):
        self.resolver_patch.stop()
        install = self.root / "Programs" / "tirion" / "tirion.exe"
        install.parent.mkdir(parents=True)
        install.write_bytes(b"synthetic executable placeholder")
        with patch.dict("os.environ", {
            "TIRION_CLI": "", "LOCALAPPDATA": str(self.root),
        }, clear=False), patch.object(tirion_agent.shutil, "which", return_value=None):
            self.assertEqual(self.real_resolver(), str(install.resolve()))

    def test_tirion_discovery_fails_clearly_when_unavailable(self):
        self.resolver_patch.stop()
        with patch.dict("os.environ", {"TIRION_CLI": "", "LOCALAPPDATA": ""}, clear=False), \
                patch.object(tirion_agent.shutil, "which", return_value=None):
            with self.assertRaisesRegex(FileNotFoundError, "set TIRION_CLI"):
                self.real_resolver()

    def test_successful_handoff_captures_exact_source_and_separate_stderr(self):
        source = self.make_source("def reviewed():\r\n    return 7\r\n")
        observed = self.mock_completed_process(
            synthetic_cli_payload(),
            stderr=b"tirion: session sess_synthetic001\r\nnormal diagnostic\r\n",
        )
        result = tirion_agent.run_tirion_task(
            "Review inline source.", str(self.root), ["src/example.py"], timeout_seconds=60
        )

        raw = source.read_bytes()
        entry = result["source_manifest"][0]
        self.assertEqual(entry["path"], "src/example.py")
        self.assertEqual(entry["content"], raw.decode("utf-8"))
        self.assertEqual(entry["sha256"], hashlib.sha256(raw).hexdigest())
        supplied_prompt = observed["input"].decode("utf-8")
        self.assertIn("Repository path: src/example.py", supplied_prompt)
        self.assertIn(raw.decode("utf-8"), supplied_prompt)
        self.assertEqual(observed["command"][-2:], ["--prompt", "-"])
        self.assertEqual(
            observed["timeout"], 60 + tirion_agent.PROCESS_SHUTDOWN_GRACE_SECONDS
        )
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["session_id"], "sess_synthetic001")
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(result["review_text"], "No clear issue was found.")
        self.assertTrue(result["task_request"]["response_accepted"])
        self.assertIn("normal diagnostic", result["stderr"])
        self.assertEqual(result["evidence"]["handoff"]["transport"], "stdin")

    def test_default_timeout_is_360_seconds_with_existing_shutdown_grace(self):
        self.make_source()
        observed = self.mock_completed_process(synthetic_cli_payload())

        result = tirion_agent.run_tirion_task(
            "Review inline source.", str(self.root), ["src/example.py"]
        )

        self.assertEqual(tirion_agent.DEFAULT_TIMEOUT, 360)
        self.assertEqual(
            observed["command"][observed["command"].index("--timeout") + 1],
            "360",
        )
        self.assertEqual(
            observed["timeout"],
            360 + tirion_agent.PROCESS_SHUTDOWN_GRACE_SECONDS,
        )
        self.assertEqual(tirion_agent.PROCESS_SHUTDOWN_GRACE_SECONDS, 15)
        self.assertEqual(result["status"], "completed")

    def test_nonzero_execution_fails_even_with_completed_payload(self):
        self.make_source()
        self.mock_completed_process(
            synthetic_cli_payload(), returncode=1,
            stderr=b"tirion: session sess_synthetic001\n",
        )
        result = tirion_agent.run_tirion_task(
            "Review.", str(self.root), ["src/example.py"]
        )
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["exit_code"], 1)

    def test_missing_review_fails_closed(self):
        self.make_source()
        self.mock_completed_process(synthetic_cli_payload(review="  "))
        result = tirion_agent.run_tirion_task(
            "Review.", str(self.root), ["src/example.py"]
        )
        self.assertEqual(result["status"], "invalid_output")
        self.assertFalse(result["review_text"].strip())
        self.assertEqual(result["evidence"]["review"]["status"], "missing")

    def test_missing_accepted_task_request_fails_closed(self):
        self.make_source()
        payload = synthetic_cli_payload()
        payload["usage"]["turn"]["provider_requests"][0]["response_accepted"] = False
        self.mock_completed_process(payload)
        result = tirion_agent.run_tirion_task(
            "Review.", str(self.root), ["src/example.py"]
        )
        self.assertEqual(result["status"], "invalid_output")
        self.assertIsNone(result["task_request"])

    def test_session_banner_must_match_result_session(self):
        self.make_source()
        self.mock_completed_process(
            synthetic_cli_payload(), stderr=b"tirion: session sess_different001\n"
        )
        result = tirion_agent.run_tirion_task(
            "Review.", str(self.root), ["src/example.py"]
        )
        self.assertEqual(result["status"], "invalid_output")
        self.assertIn("consistent session", result["error"])

    def test_timeout_preserves_banner_and_does_not_claim_success(self):
        self.make_source()

        def timeout(command, **kwargs):
            if command[-2:] == ["config", "dump"]:
                return subprocess.CompletedProcess(
                    command, 0, SYNTHETIC_LOCAL_CONFIG.encode("utf-8"), b""
                )
            raise subprocess.TimeoutExpired(
                command, kwargs["timeout"],
                output=b"", stderr=b"tirion: session sess_timeout001\n",
            )

        with patch.object(tirion_agent.subprocess, "run", timeout):
            result = tirion_agent.run_tirion_task(
                "Review.", str(self.root), ["src/example.py"]
            )
        self.assertEqual(result["status"], "timed_out")
        self.assertEqual(result["session_id"], "sess_timeout001")
        self.assertIsNone(result["exit_code"])

    def test_invalid_output_and_missing_executable_fail_closed(self):
        self.make_source()
        self.mock_completed_process(b"not result JSON")
        result = tirion_agent.run_tirion_task(
            "Review.", str(self.root), ["src/example.py"]
        )
        self.assertEqual(result["status"], "invalid_output")

        def missing(command, **kwargs):
            if command[-2:] == ["config", "dump"]:
                return subprocess.CompletedProcess(
                    command, 0, SYNTHETIC_LOCAL_CONFIG.encode("utf-8"), b""
                )
            raise FileNotFoundError()

        with patch.object(tirion_agent.subprocess, "run", missing):
            result = tirion_agent.run_tirion_task(
                "Review.", str(self.root), ["src/example.py"]
            )
        self.assertEqual(result["status"], "unavailable")
        self.assertIn("not found", result["error"])

    def test_nonlocal_configuration_blocks_before_model_request(self):
        self.make_source()

        def config_only(command, **kwargs):
            self.assertEqual(command[-2:], ["config", "dump"])
            remote = SYNTHETIC_LOCAL_CONFIG.replace(
                "provider = ollama", "provider = openai"
            )
            return subprocess.CompletedProcess(command, 0, remote.encode(), b"")

        with patch.object(tirion_agent.subprocess, "run", config_only):
            result = tirion_agent.run_tirion_task(
                "Review.", str(self.root), ["src/example.py"]
            )
        self.assertEqual(result["status"], "blocked")
        self.assertIn("local Ollama", result["error"])

    def test_invalid_or_duplicate_paths_are_rejected_before_launch(self):
        self.make_source()
        with patch.object(
            tirion_agent.subprocess,
            "run",
            side_effect=AssertionError("Tirion must not start for invalid paths"),
        ):
            for files in ([], ["../secret.py"], ["src/example.py", "src/example.py"]):
                with self.subTest(files=files):
                    with self.assertRaises(ValueError):
                        tirion_agent.run_tirion_task("Review.", str(self.root), files)

    def test_source_limit_fails_closed_before_launch(self):
        source = self.make_source("x" * (tirion_agent.MAX_INLINE_SOURCE_BYTES + 1))
        with patch.object(
            tirion_agent.subprocess,
            "run",
            side_effect=AssertionError("Oversized source must not start Tirion"),
        ):
            with self.assertRaisesRegex(ValueError, "inline review limit"):
                tirion_agent.run_tirion_task(
                    "Review.", str(self.root), ["src/example.py"]
                )


if __name__ == "__main__":
    unittest.main()
