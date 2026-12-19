
import threading
import time
from pathlib import Path

from src.monitoring import manager as manager_module


class FakeMonitor:
    def __init__(
        self,
        repository_path,
        interval_seconds=300,
        review_interval_seconds=1800,
    ):
        self.repository = Path(repository_path).resolve()
        self.interval_seconds = interval_seconds
        self.review_interval_seconds = review_interval_seconds
        self.stop_requested = False
        self.stop_event = threading.Event()

    def run(self):
        self.stop_event.wait()

    def request_stop(self):
        self.stop_requested = True
        self.stop_event.set()


def test_manager_starts_and_stops_worker(tmp_path, monkeypatch):
    monkeypatch.setattr(
        manager_module,
        "ContinuousMonitor",
        FakeMonitor,
    )

    manager = manager_module.MonitoringManager()

    start_result = manager.start(str(tmp_path))

    assert start_result["status"] == "running"
    assert start_result["repository"] == str(tmp_path.resolve())

    status = manager.get_status()
    assert status["status"] == "running"
    assert status["worker_alive"] is True

    stop_result = manager.stop()

    assert stop_result["status"] == "stopping"
    assert manager.monitor.stop_requested is True

    manager.worker.join(timeout=2)

    status = manager.get_status()
    assert status["status"] == "stopped"
    assert status["worker_alive"] is False
    assert status["finished_at"] is not None


def test_manager_stop_when_idle():
    manager = manager_module.MonitoringManager()

    result = manager.stop()

    assert result["status"] == "idle"
    assert result["message"] == "No active monitoring worker."


def test_manager_records_unexpected_worker_failure(tmp_path, monkeypatch):
    class CrashingMonitor(FakeMonitor):
        def run(self):
            raise RuntimeError("simulated worker crash")

    monkeypatch.setattr(
        manager_module,
        "ContinuousMonitor",
        CrashingMonitor,
    )

    manager = manager_module.MonitoringManager()
    manager.start(str(tmp_path))

    manager.worker.join(timeout=2)

    status = manager.get_status()

    assert status["status"] == "failed"
    assert status["worker_alive"] is False
    assert status["finished_at"] is not None
    assert status["last_error"] == "simulated worker crash"
