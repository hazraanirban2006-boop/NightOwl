
import json
from datetime import datetime
import hashlib
import threading


import pytest

from src.monitoring import engine
from src.agents.evidence import calculate_source_manifest_digest


def create_repository(tmp_path):
    repository = tmp_path / "NightOwl"
    repository.mkdir(parents=True)
    (repository / "src").mkdir()
    (repository / "src" / "example.py").write_text(
        "print('hello')",
        encoding="utf-8",
    )
    return repository


def successful_workflow():
    source = "def example():\n    return 'inline'\n"
    manifest = [{
        "path": "src/example.py",
        "sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
        "content": source,
    }]
    tirion_evidence = {
        "status": "completed",
        "session_id": "tirion-session-456",
        "exit_code": 0,
        "started_at": "2026-12-19T09:59:58+00:00",
        "finished_at": "2026-12-19T09:59:59+00:00",
        "duration_ms": 900,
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
            "input_tokens": 25,
            "output_tokens": 5,
        },
        "review": {"status": "completed", "text": "Reviewed example."},
    }
    omega_review = {
        "structured": True,
        "summary": "Synthetic Omega review.",
        "files_reviewed": ["src/example.py"],
        "findings": [],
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
        "workflow": {"status": "completed"},
        "scan_summary": {"total_issues": 0},
        "sonarqube": sonarqube,
        "omega_review": {
            "status": "completed",
            "structured": True,
            "session_id": "test-session-123",
            "exit_code": 0,
            "duration_ms": 1250,
            "started_at": "2026-12-19T10:00:00+00:00",
            "finished_at": "2026-12-19T10:00:01+00:00",
            "parse_error": None,
            "review": omega_review,
        },
        "tirion_review": {
            "status": "completed",
            "structured": False,
            "tool_evidence": False,
            "source_handoff_evidence": True,
            "session_id": "tirion-session-456",
            "exit_code": 0,
            "duration_ms": 900,
            "started_at": "2026-12-19T09:59:58+00:00",
            "finished_at": "2026-12-19T09:59:59+00:00",
            "requested_files": ["src/example.py"],
            "verified_source_files": ["src/example.py"],
            "verified_read_files": [],
            "source_manifest": manifest,
            "evidence": tirion_evidence,
            "reviewed_files": [],
            "missing_files": [],
            "review_output": "Reviewed example.",
            "raw_output": "tirion raw result",
            "error": None,
        },
    }


def read_events(monitor):
    return [
        json.loads(line)
        for line in monitor.log_path.read_text(
            encoding="utf-8",
        ).splitlines()
    ]


def test_repository_hash_changes_when_file_content_changes(tmp_path):
    repository = create_repository(tmp_path)

    original_hash = engine.calculate_repository_hash(repository)

    (repository / "src" / "example.py").write_text(
        "print('changed')",
        encoding="utf-8",
    )

    changed_hash = engine.calculate_repository_hash(repository)

    assert original_hash != changed_hash


def test_repository_hash_ignores_logs_and_virtual_environment(tmp_path):
    repository = create_repository(tmp_path)

    original_hash = engine.calculate_repository_hash(repository)

    logs = repository / "logs"
    logs.mkdir()
    (logs / "monitor_events.jsonl").write_text(
        "test event",
        encoding="utf-8",
    )

    venv = repository / ".venv"
    venv.mkdir()
    (venv / "ignored.py").write_text(
        "print('ignored')",
        encoding="utf-8",
    )

    updated_hash = engine.calculate_repository_hash(repository)

    assert original_hash == updated_hash


def test_first_cycle_runs_workflow_and_saves_state(
    tmp_path,
    monkeypatch,
):
    repository = create_repository(tmp_path)
    calls = []

    def fake_workflow(*args, **kwargs):
        calls.append((args, kwargs))
        return successful_workflow()

    monkeypatch.setattr(engine, "run_quality_workflow", fake_workflow)

    monitor = engine.ContinuousMonitor(str(repository))
    result = monitor.run_cycle()

    assert result["status"] == "completed"
    assert len(calls) == 1
    assert monitor.state["completed_cycles"] == 1
    assert monitor.state_path.exists()


def test_monitor_passes_enable_remediation_false_to_workflow(
    tmp_path, monkeypatch
):
    """Monitoring cycles must explicitly keep remediation disabled."""
    repository = create_repository(tmp_path)
    captured_kwargs = []

    def fake_workflow(*args, **kwargs):
        captured_kwargs.append(kwargs)
        return successful_workflow()

    monkeypatch.setattr(engine, "run_quality_workflow", fake_workflow)

    monitor = engine.ContinuousMonitor(str(repository))
    monitor.run_cycle()

    assert len(captured_kwargs) == 1
    assert captured_kwargs[0].get("enable_remediation") is False


def test_completed_cycle_records_audit_metadata(
    tmp_path,
    monkeypatch,
):
    repository = create_repository(tmp_path)

    monkeypatch.setattr(
        engine,
        "run_quality_workflow",
        lambda *args, **kwargs: successful_workflow(),
    )

    monitor = engine.ContinuousMonitor(str(repository))
    monitor.run_cycle()

    events = read_events(monitor)
    completed = next(
        event for event in events
        if event["status"] == "completed"
    )

    assert completed["cycle_id"]
    assert completed["repository_hash"]
    assert completed["omega_session_id"] == "test-session-123"
    assert completed["omega_exit_code"] == 0
    assert completed["omega_duration_ms"] == 1250
    assert completed["omega_status"] == "completed"
    assert completed["omega_structured"] is True
    assert completed["omega_parse_error"] is None
    assert completed["review_reason"] == "repository_changed"

    assert completed["omega_started_at"] == (
        "2026-12-19T10:00:00+00:00"
    )
    assert completed["omega_finished_at"] == (
        "2026-12-19T10:00:01+00:00"
    )
    assert completed["tirion_session_id"] == "tirion-session-456"
    assert completed["tirion_exit_code"] == 0
    assert completed["tirion_duration_ms"] == 900
    assert completed["tirion_status"] == "completed"
    assert completed["tirion_structured"] is False
    assert completed["tirion_tool_evidence"] is False
    assert completed["tirion_source_handoff_evidence"] is True
    assert completed["tirion_requested_files"] == ["src/example.py"]
    assert completed["tirion_verified_source_files"] == ["src/example.py"]
    assert completed["tirion_verified_read_files"] == []
    assert completed["tirion_reviewed_files"] == []
    assert completed["tirion_review_output"] == "Reviewed example."
    assert completed["tirion_raw_output"] == "tirion raw result"
    assert completed["tirion_error"] is None
    assert completed["tirion_started_at"] == (
        "2026-12-19T09:59:58+00:00"
    )
    assert completed["tirion_finished_at"] == (
        "2026-12-19T09:59:59+00:00"
    )


def test_cycle_timestamps_are_timezone_aware(
    tmp_path,
    monkeypatch,
):
    repository = create_repository(tmp_path)

    monkeypatch.setattr(
        engine,
        "run_quality_workflow",
        lambda *args, **kwargs: successful_workflow(),
    )

    monitor = engine.ContinuousMonitor(str(repository))
    monitor.run_cycle()

    completed = next(
        event for event in read_events(monitor)
        if event["status"] == "completed"
    )

    started_at = datetime.fromisoformat(
        completed["cycle_started_at"]
    )
    finished_at = datetime.fromisoformat(
        completed["cycle_finished_at"]
    )

    assert started_at.tzinfo is not None
    assert finished_at.tzinfo is not None
    assert finished_at >= started_at


def test_each_cycle_has_a_unique_id(
    tmp_path,
    monkeypatch,
):
    repository = create_repository(tmp_path)

    monkeypatch.setattr(
        engine,
        "run_quality_workflow",
        lambda *args, **kwargs: successful_workflow(),
    )

    monitor = engine.ContinuousMonitor(
        str(repository),
        interval_seconds=1,
        review_interval_seconds=1800,
    )

    monitor.run_cycle()
    monitor.run_cycle()

    events = read_events(monitor)

    cycle_ids = [
        event["cycle_id"]
        for event in events
        if event["status"] in ("completed", "heartbeat")
    ]

    assert len(cycle_ids) == 2
    assert all(cycle_ids)
    assert len(set(cycle_ids)) == 2


def test_unchanged_repository_records_heartbeat(tmp_path, monkeypatch):
    repository = create_repository(tmp_path)
    calls = []

    def fake_workflow(*args, **kwargs):
        calls.append(True)
        return successful_workflow()

    monkeypatch.setattr(engine, "run_quality_workflow", fake_workflow)

    monitor = engine.ContinuousMonitor(
        str(repository),
        interval_seconds=1,
        review_interval_seconds=1800,
    )

    first_result = monitor.run_cycle()
    second_result = monitor.run_cycle()

    assert first_result["status"] == "completed"
    assert second_result["status"] == "heartbeat"
    assert len(calls) == 1

    events = read_events(monitor)

    assert events[-1]["status"] == "heartbeat"
    assert events[-1]["cycle_id"]
    assert events[-1]["repository_hash"]


def test_failed_workflow_does_not_update_successful_state(
    tmp_path,
    monkeypatch,
):
    repository = create_repository(tmp_path)

    def failed_workflow(*args, **kwargs):
        return {
            "workflow": {"status": "completed"},
            "scan_summary": {"total_issues": 0},
            "omega_review": {
                "status": "failed",
                "structured": False,
            },
        }

    monkeypatch.setattr(engine, "run_quality_workflow", failed_workflow)

    monitor = engine.ContinuousMonitor(str(repository))

    with pytest.raises(RuntimeError):
        monitor.run_cycle()

    assert monitor.state["last_successful_hash"] is None
    assert monitor.state["completed_cycles"] == 0
    assert not monitor.state_path.exists()


def test_invalid_inline_tirion_evidence_fails_cycle_without_checkpoint(
    tmp_path,
    monkeypatch,
):
    invalid_cases = {
        "missing_manifest": lambda result: result["tirion_review"]["evidence"].pop(
            "source_manifest"
        ),
        "hash_mismatch": lambda result: result["tirion_review"]["evidence"][
            "source_manifest"
        ][0].update({"content": "altered source"}),
        "missing_review": lambda result: result["tirion_review"]["evidence"].update(
            {"review": {"status": "missing", "text": ""}}
        ),
        "timeout": lambda result: result["tirion_review"].update(
            {"status": "timed_out", "exit_code": None}
        ),
        "nonzero_exit": lambda result: result["tirion_review"].update(
            {"exit_code": 1}
        ),
    }

    for name, corrupt in invalid_cases.items():
        repository = create_repository(tmp_path / name)
        result = successful_workflow()
        corrupt(result)
        monkeypatch.setattr(
            engine,
            "run_quality_workflow",
            lambda *args, _result=result, **kwargs: _result,
        )
        monitor = engine.ContinuousMonitor(str(repository))

        with pytest.raises(RuntimeError):
            monitor.run_cycle()

        assert monitor.state["last_successful_hash"] is None
        assert monitor.state["completed_cycles"] == 0
        assert not monitor.state_path.exists()
        failed = read_events(monitor)[-1]
        assert failed["status"] == "failed"
        assert failed["tirion_tool_evidence"] is False
        assert failed["tirion_verified_read_files"] == []


def test_omega_evidence_is_still_required_for_monitor_success(
    tmp_path,
    monkeypatch,
):
    repository = create_repository(tmp_path)
    result = successful_workflow()
    result["omega_review"] = {
        "status": "completed",
        "structured": False,
        "session_id": "test-session-123",
        "exit_code": 0,
        "review": {"summary": "", "structured": False},
    }
    monkeypatch.setattr(engine, "run_quality_workflow", lambda *a, **k: result)
    monitor = engine.ContinuousMonitor(str(repository))

    with pytest.raises(RuntimeError):
        monitor.run_cycle()

    assert monitor.state["last_successful_hash"] is None
    assert monitor.state["completed_cycles"] == 0


def test_failed_cycle_records_started_and_failed_events(
    tmp_path,
    monkeypatch,
):
    repository = create_repository(tmp_path)

    def failed_workflow(*args, **kwargs):
        return {
            "workflow": {"status": "completed"},
            "scan_summary": {"total_issues": 0},
            "omega_review": {
                "status": "failed",
                "structured": False,
                "session_id": "failed-session",
                "exit_code": 1,
                "duration_ms": 5000,
                "started_at": "2026-12-19T10:00:00+00:00",
                "finished_at": "2026-12-19T10:00:05+00:00",
                "parse_error": "Review was not structured",
            },
            "tirion_review": {
                "status": "timed_out",
                "structured": False,
                "tool_evidence": False,
                "session_id": "tirion-timeout-session",
                "exit_code": None,
                "duration_ms": 180000,
                "started_at": "2026-12-19T09:59:00+00:00",
                "finished_at": "2026-12-19T10:02:00+00:00",
                "requested_files": ["src/example.py"],
                "reviewed_files": [],
                "missing_files": ["src/example.py"],
                "review_output": "partial output",
                "raw_output": "partial raw output",
                "error": "Tirion timed out",
            },
        }

    monkeypatch.setattr(engine, "run_quality_workflow", failed_workflow)

    monitor = engine.ContinuousMonitor(str(repository))

    with pytest.raises(RuntimeError):
        monitor.run_cycle()

    events = read_events(monitor)

    assert [event["status"] for event in events] == [
        "started",
        "failed",
    ]

    started, failed = events

    assert started["cycle_id"]
    assert failed["cycle_id"] == started["cycle_id"]
    assert failed["omega_session_id"] == "failed-session"
    assert failed["omega_exit_code"] == 1
    assert failed["omega_duration_ms"] == 5000
    assert failed["omega_status"] == "failed"
    assert failed["omega_structured"] is False
    assert failed["tirion_status"] == "timed_out"
    assert failed["tirion_session_id"] == "tirion-timeout-session"
    assert failed["tirion_missing_files"] == ["src/example.py"]
    assert failed["tirion_review_output"] == "partial output"
    assert failed["tirion_error"] == "Tirion timed out"


def test_monitor_restores_persisted_state(tmp_path, monkeypatch):
    repository = create_repository(tmp_path)

    monkeypatch.setattr(
        engine,
        "run_quality_workflow",
        lambda *args, **kwargs: successful_workflow(),
    )

    first_monitor = engine.ContinuousMonitor(str(repository))
    first_monitor.run_cycle()

    restored_monitor = engine.ContinuousMonitor(str(repository))

    assert restored_monitor.state["completed_cycles"] == 1
    assert (
        restored_monitor.state["last_successful_hash"]
        == first_monitor.state["last_successful_hash"]
    )
    assert restored_monitor.state["last_successful_scan"] is not None


def test_configuration_file_changes_trigger_new_hash(tmp_path):
    repository = create_repository(tmp_path)

    config_file = repository / "requirements.txt"
    config_file.write_text("fastapi\n", encoding="utf-8")

    original_hash = engine.calculate_repository_hash(repository)

    config_file.write_text(
        "fastapi\nuvicorn\n",
        encoding="utf-8",
    )

    updated_hash = engine.calculate_repository_hash(repository)

    assert original_hash != updated_hash


def test_request_stop_sets_stop_event(tmp_path):
    monitor = engine.ContinuousMonitor(str(tmp_path))
    monitor.request_stop()

    assert monitor.stop_event.is_set()


def test_monitor_rejects_invalid_state_schema(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()

    (logs / "monitor_state.json").write_text(
        json.dumps({"completed_cycles": 3}),
        encoding="utf-8",
    )

    with pytest.raises(RuntimeError, match="invalid schema"):
        engine.ContinuousMonitor(str(tmp_path))


def test_monitor_rejects_negative_cycle_count(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()

    (logs / "monitor_state.json").write_text(
        json.dumps({
            "last_successful_hash": None,
            "last_successful_scan": None,
            "completed_cycles": -1,
        }),
        encoding="utf-8",
    )

    with pytest.raises(RuntimeError, match="invalid cycle count"):
        engine.ContinuousMonitor(str(tmp_path))


def test_scheduled_review_runs_when_repository_is_unchanged(
    tmp_path,
    monkeypatch,
):
    repository = create_repository(tmp_path)
    calls = []

    def fake_workflow(*args, **kwargs):
        calls.append(True)
        return successful_workflow()

    monkeypatch.setattr(engine, "run_quality_workflow", fake_workflow)

    monitor = engine.ContinuousMonitor(
        str(repository),
        interval_seconds=1,
        review_interval_seconds=60,
    )

    first_result = monitor.run_cycle()

    # Simulate a review that is older than the configured interval.
    monitor.state["last_successful_review"] = "2000-01-01T00:00:00+00:00"

    second_result = monitor.run_cycle()

    assert first_result["status"] == "completed"
    assert second_result["status"] == "completed"
    assert second_result["review_reason"] == "scheduled"
    assert len(calls) == 2
    assert monitor.state["completed_cycles"] == 2


def test_monitor_migrates_older_state_schema(tmp_path):
    repository = create_repository(tmp_path)
    logs_dir = repository / "logs"
    logs_dir.mkdir()

    old_state = {
        "last_successful_hash": "a" * 64,
        "last_successful_scan": "2026-12-18T10:00:00+00:00",
        "completed_cycles": 3,
    }

    state_path = logs_dir / "monitor_state.json"
    state_path.write_text(
        json.dumps(old_state),
        encoding="utf-8",
    )

    monitor = engine.ContinuousMonitor(
        str(repository),
        interval_seconds=1,
        review_interval_seconds=1800,
    )

    assert monitor.state["completed_cycles"] == 3
    assert (
        monitor.state["last_successful_review"]
        == old_state["last_successful_scan"]
    )


def test_monitor_rejects_malformed_timestamp(tmp_path):
    repository = create_repository(tmp_path)
    logs_dir = repository / "logs"
    logs_dir.mkdir()

    invalid_state = {
        "last_successful_hash": "a" * 64,
        "last_successful_scan": "not-a-timestamp",
        "last_successful_review": "2026-12-18T10:00:00+00:00",
        "completed_cycles": 3,
    }

    (logs_dir / "monitor_state.json").write_text(
        json.dumps(invalid_state),
        encoding="utf-8",
    )

    with pytest.raises(RuntimeError, match="invalid timestamp"):
        engine.ContinuousMonitor(str(repository))


def test_monitor_rejects_timestamp_without_timezone(tmp_path):
    repository = create_repository(tmp_path)
    logs_dir = repository / "logs"
    logs_dir.mkdir()

    invalid_state = {
        "last_successful_hash": "a" * 64,
        "last_successful_scan": "2026-12-18T10:00:00",
        "last_successful_review": "2026-12-18T10:00:00+00:00",
        "completed_cycles": 3,
    }

    (logs_dir / "monitor_state.json").write_text(
        json.dumps(invalid_state),
        encoding="utf-8",
    )

    with pytest.raises(
        RuntimeError,
        match="must include a timezone",
    ):
        engine.ContinuousMonitor(str(repository))

def test_process_lock_rejects_second_monitor(tmp_path):
    from src.monitoring.engine import repository_process_lock

    repository = tmp_path.resolve()
    (repository / "logs").mkdir(exist_ok=True)

    with repository_process_lock(repository):
        with pytest.raises(RuntimeError, match="already active"):
            with repository_process_lock(repository):
                pass


def test_process_lock_releases_after_exception(tmp_path):
    from src.monitoring.engine import repository_process_lock

    repository = tmp_path.resolve()
    (repository / "logs").mkdir(exist_ok=True)

    with pytest.raises(ValueError):
        with repository_process_lock(repository):
            raise ValueError("simulated failure")

    with repository_process_lock(repository):
        assert (repository / "logs" / "monitor.lock").exists()


def test_process_lock_rejects_second_thread(tmp_path):
    from src.monitoring.engine import repository_process_lock

    repository = tmp_path.resolve()
    (repository / "logs").mkdir(exist_ok=True)

    acquired = threading.Event()
    release = threading.Event()
    errors = []

    def first_monitor():
        try:
            with repository_process_lock(repository):
                acquired.set()
                release.wait(timeout=5)
        except Exception as error:
            errors.append(error)

    worker = threading.Thread(target=first_monitor)
    worker.start()

    try:
        assert acquired.wait(timeout=2)

        with pytest.raises(RuntimeError, match="already active"):
            with repository_process_lock(repository):
                pass
    finally:
        release.set()
        worker.join(timeout=5)

    assert not worker.is_alive()
    assert errors == []


def test_checkpoint_failure_is_recovered_from_completed_event(
    tmp_path,
    monkeypatch,
):
    repository = create_repository(tmp_path)

    monkeypatch.setattr(
        engine,
        "run_quality_workflow",
        lambda *args, **kwargs: successful_workflow(),
    )

    monitor = engine.ContinuousMonitor(str(repository))

    def fail_checkpoint_save():
        raise OSError("simulated checkpoint write failure")

    monkeypatch.setattr(monitor, "save_state", fail_checkpoint_save)

    with pytest.raises(OSError, match="checkpoint write failure"):
        monitor.run_cycle()

    events = read_events(monitor)

    assert [event["status"] for event in events] == [
        "started",
        "completed",
    ]

    assert monitor.state["completed_cycles"] == 1
    assert not monitor.state_path.exists()

    # Restore normal methods before simulating a fresh process.
    monkeypatch.undo()

    restarted_monitor = engine.ContinuousMonitor(str(repository))

    recovered_count = restarted_monitor.recover_state_from_events()

    assert recovered_count == 1
    assert restarted_monitor.state["completed_cycles"] == 1
    assert restarted_monitor.state_path.exists()
    assert restarted_monitor.state["last_successful_hash"] is not None


def test_recovery_does_not_count_duplicate_cycle_ids(
    tmp_path,
    monkeypatch,
):
    repository = create_repository(tmp_path)

    monkeypatch.setattr(
        engine,
        "run_quality_workflow",
        lambda *args, **kwargs: successful_workflow(),
    )

    monitor = engine.ContinuousMonitor(str(repository))
    monitor.run_cycle()

    events = read_events(monitor)
    completed_event = next(
        event for event in events
        if event["status"] == "completed"
    )

    # Simulate a duplicated log record with the same cycle ID.
    with monitor.log_path.open("a", encoding="utf-8") as log_file:
        log_file.write(json.dumps(completed_event) + "\n")

    # Simulate a missing checkpoint.
    monitor.state_path.unlink()

    restarted_monitor = engine.ContinuousMonitor(str(repository))

    first_recovery = restarted_monitor.recover_state_from_events()
    second_recovery = restarted_monitor.recover_state_from_events()

    assert first_recovery == 1
    assert second_recovery == 0
    assert restarted_monitor.state["completed_cycles"] == 1
