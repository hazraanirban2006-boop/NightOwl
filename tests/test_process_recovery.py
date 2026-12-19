
import subprocess
import sys

from src.monitoring.engine import ContinuousMonitor


def test_recovers_completed_event_after_process_crash(tmp_path):
    repository = tmp_path.resolve()
    logs = repository / "logs"
    logs.mkdir()

    child_code = """
import os
import sys
from pathlib import Path
from src.monitoring.engine import ContinuousMonitor

repository = Path(sys.argv[1])
monitor = ContinuousMonitor(repository)

monitor.record_event({
    "status": "completed",
    "cycle_id": "crash-recovery-test-cycle",
    "repository_hash": "a" * 64,
    "cycle_finished_at": "2026-12-19T12:00:00+00:00",
    "omega_status": "completed",
    "omega_structured": True,
})

# Abruptly terminate before saving the checkpoint.
os._exit(23)
"""

    process = subprocess.run(
        [sys.executable, "-c", child_code, str(repository)],
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert process.returncode == 23, process.stderr
    assert not (logs / "monitor_state.json").exists()

    restarted_monitor = ContinuousMonitor(repository)
    recovered = restarted_monitor.recover_state_from_events()

    assert recovered == 1
    assert restarted_monitor.state["completed_cycles"] == 1
    assert restarted_monitor.state["last_successful_hash"] == "a" * 64
    assert (logs / "monitor_state.json").exists()
