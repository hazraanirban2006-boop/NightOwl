
import threading
import time

from src.monitoring import manager as manager_module


class FakeMonitor:
    def __init__(self, repository_path, interval_seconds):
        self.repository = type(
            "Repository",
            (),
            {"__str__": lambda self: repository_path},
        )()
        self.stop_event = threading.Event()

    def run(self):
        self.stop_event.wait(timeout=5)

    def request_stop(self):
        self.stop_event.set()


def test_manager_starts_and_stops_worker(tmp_path, monkeypatch):
    monkeypatch.setattr(
        manager_module,
        "ContinuousMonitor",
        FakeMonitor,
    )

    manager = manager_module.MonitoringManager()

    started = manager.start(str(tmp_path), interval_seconds=1)
    assert started["status"] == "running"

    duplicate = manager.start(str(tmp_path), interval_seconds=1)
    assert duplicate["message"] == "Monitoring is already running."

    stopped = manager.stop()
    assert stopped["status"] == "stopping"

    manager.worker.join(timeout=3)

    assert not manager.worker.is_alive()
    assert manager.get_status()["status"] == "stopped"


def test_manager_stop_when_idle():
    manager = manager_module.MonitoringManager()

    result = manager.stop()

    assert result["status"] == "idle"
    assert result["message"] == "No active monitoring worker."
