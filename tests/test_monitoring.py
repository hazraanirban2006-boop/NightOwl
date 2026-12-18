
import json

import pytest

from src.monitoring import engine


def create_repository(tmp_path):
    repository = tmp_path / "NightOwl"
    repository.mkdir()
    (repository / "src").mkdir()
    (repository / "src" / "example.py").write_text(
        "print('hello')",
        encoding="utf-8",
    )
    return repository


def successful_workflow():
    return {
        "workflow": {"status": "completed"},
        "scan_summary": {"total_issues": 0},
        "omega_review": {
            "status": "completed",
            "structured": True,
        },
    }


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


def test_unchanged_repository_skips_workflow(
    tmp_path,
    monkeypatch,
):
    repository = create_repository(tmp_path)
    calls = []

    def fake_workflow(*args, **kwargs):
        calls.append(True)
        return successful_workflow()

    monkeypatch.setattr(engine, "run_quality_workflow", fake_workflow)

    monitor = engine.ContinuousMonitor(str(repository))

    first_result = monitor.run_cycle()
    second_result = monitor.run_cycle()

    assert first_result["status"] == "completed"
    assert second_result["status"] == "unchanged"
    assert len(calls) == 1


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
    from src.monitoring.engine import ContinuousMonitor

    monitor = ContinuousMonitor(str(tmp_path))
    monitor.request_stop()

    assert monitor.stop_event.is_set()