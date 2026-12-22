"""Crash recovery tests use synthetic evidence and no live agents."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class ProcessRecoveryTests(unittest.TestCase):
    def test_recovers_completed_inline_handoff_after_process_crash(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = Path(temp_dir).resolve()
            logs = repository / "logs"
            logs.mkdir()

            child_code = r'''
import hashlib
import json
import os
import sys
from pathlib import Path
from src.agents.evidence import calculate_source_manifest_digest
from src.monitoring.engine import ContinuousMonitor

repository = Path(sys.argv[1])
monitor = ContinuousMonitor(repository)
source = "def example():\n    return 'inline'\n"
manifest = [{
    "path": "src/example.py",
    "sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
    "content": source,
}]
tirion = {
    "status": "completed",
    "session_id": "tirion-session-recovery",
    "exit_code": 0,
    "started_at": "2026-12-19T11:59:58+00:00",
    "finished_at": "2026-12-19T11:59:59+00:00",
    "duration_ms": 900,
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
        "input_tokens": 20, "output_tokens": 5,
    },
    "review": {"status": "completed", "text": "Synthetic Tirion review."},
}
omega = {
    "status": "completed",
    "session_id": "omega-session-recovery",
    "exit_code": 0,
    "review": {
        "structured": True,
        "summary": "Synthetic Omega review.",
        "files_reviewed": ["src/example.py"],
        "findings": [],
        "recommendations": [],
    },
}
monitor.record_event({
    "status": "completed",
    "cycle_id": "crash-recovery-test-cycle",
    "repository_hash": "a" * 64,
    "cycle_started_at": "2026-12-19T11:59:00+00:00",
    "cycle_finished_at": "2026-12-19T12:00:00+00:00",
    "tirion_status": "completed",
    "tirion_session_id": tirion["session_id"],
    "tirion_exit_code": 0,
    "tirion_structured": False,
    "tirion_tool_evidence": False,
    "tirion_source_handoff_evidence": True,
    "tirion_requested_files": ["src/example.py"],
    "tirion_verified_source_files": ["src/example.py"],
    "tirion_verified_read_files": [],
    "tirion_reviewed_files": [],
    "tirion_missing_files": [],
    "tirion_source_manifest": manifest,
    "tirion_review_output": "Synthetic Tirion review.",
    "tirion_evidence": tirion,
    "omega_status": "completed",
    "omega_session_id": omega["session_id"],
    "omega_exit_code": 0,
    "omega_structured": True,
    "omega_evidence": omega,
    "sonarqube_evidence": {
        "status": "completed",
        "project_key": "nightowl-synthetic",
        "revision": "a" * 40,
        "exit_code": 0,
        "quality_gate_status": "PASSED",
        "started_at": "2026-12-19T12:00:00+00:00",
        "finished_at": "2026-12-19T12:00:01+00:00",
        "duration_ms": 1000,
        "work_directory": "synthetic-scanner-artifacts",
        "output": "QUALITY GATE STATUS: PASSED",
    },
})

# Abruptly terminate before saving the checkpoint.
os._exit(23)
'''

            process = subprocess.run(
                [sys.executable, "-c", child_code, str(repository)],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(process.returncode, 23, process.stderr)
            self.assertFalse((logs / "monitor_state.json").exists())

            from src.monitoring.engine import ContinuousMonitor

            restarted_monitor = ContinuousMonitor(repository)
            recovered = restarted_monitor.recover_state_from_events()

            self.assertEqual(recovered, 1)
            self.assertEqual(restarted_monitor.state["completed_cycles"], 1)
            self.assertEqual(restarted_monitor.state["last_successful_hash"], "a" * 64)
            self.assertTrue((logs / "monitor_state.json").exists())


if __name__ == "__main__":
    unittest.main()
