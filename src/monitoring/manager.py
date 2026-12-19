
import threading
from datetime import datetime, timezone

from src.monitoring.engine import ContinuousMonitor


class MonitoringManager:
    """Manage one continuous monitoring worker."""

    def __init__(self):
        self.lock = threading.Lock()
        self.monitor = None
        self.worker = None
        self.status = "idle"
        self.started_at = None
        self.finished_at = None
        self.repository_path = None
        self.last_error = None

    def start(
        self,
        repository_path: str,
        interval_seconds: int = 300,
        review_interval_seconds: int = 1800,
    ) -> dict:
        with self.lock:
            if self.worker and self.worker.is_alive():
                return {
                    "status": self.status,
                    "message": "Monitoring is already running.",
                }

            monitor = ContinuousMonitor(
                repository_path=repository_path,
                interval_seconds=interval_seconds,
                review_interval_seconds=review_interval_seconds,
            )

            self.monitor = monitor
            self.repository_path = str(monitor.repository)
            self.status = "running"
            self.started_at = datetime.now(timezone.utc).isoformat()
            self.finished_at = None
            self.last_error = None

            self.worker = threading.Thread(
                target=self._run_worker,
                args=(monitor,),
                name="nightowl-monitor",
                daemon=False,
            )
            self.worker.start()

            return {
                "status": "running",
                "repository": self.repository_path,
                "started_at": self.started_at,
            }

    def _run_worker(self, monitor: ContinuousMonitor) -> None:
        """Run the monitor and record its final status."""

        try:
            monitor.run()

        except Exception as error:
            with self.lock:
                self.status = "failed"
                self.last_error = str(error)

        else:
            with self.lock:
                self.status = "stopped"

        finally:
            with self.lock:
                self.finished_at = datetime.now(
                    timezone.utc
                ).isoformat()

    def stop(self) -> dict:
        """Request a graceful monitoring shutdown."""

        with self.lock:
            if not self.worker or not self.worker.is_alive():
                return {
                    "status": self.status,
                    "message": "No active monitoring worker.",
                }

            self.status = "stopping"
            self.monitor.request_stop()

            return {
                "status": "stopping",
                "message": "Graceful shutdown requested.",
            }

    def get_status(self) -> dict:
        """Return the current monitoring status."""

        with self.lock:
            return {
                "status": self.status,
                "repository": self.repository_path,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "worker_alive": (
                    self.worker.is_alive()
                    if self.worker
                    else False
                ),
                "last_error": self.last_error,
            }


monitoring_manager = MonitoringManager()
