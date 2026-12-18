
import hashlib
import json
import logging
import os
import threading
import time

from datetime import datetime, timezone
from pathlib import Path

from src.orchestration.workflow import run_quality_workflow


EXCLUDED_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".omega",
    "logs",
}

SUPPORTED_SUFFIXES = {
    ".py",
    ".js",
    ".ts",
    ".jsx",
    ".tsx",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".md",
    ".txt",
    ".properties",
    ".ini",
    ".cfg",
    ".xml",
    ".html",
    ".css",
    ".sql",
    ".java",
    ".go",
    ".rs",
    ".cs",
    ".sh",
    ".ps1",
    ".bat",
}


def utc_now() -> str:
    """Return the current UTC timestamp."""
    return datetime.now(timezone.utc).isoformat()


def calculate_repository_hash(repository: Path) -> str:
    """Calculate a stable hash of supported repository files."""

    digest = hashlib.sha256()

    files = sorted(
        path
        for path in repository.rglob("*")
        if path.is_file()
        and path.suffix.lower() in SUPPORTED_SUFFIXES
        and not any(
            part in EXCLUDED_DIRS
            for part in path.relative_to(repository).parts
        )
    )

    for path in files:
        relative_path = path.relative_to(repository).as_posix()

        digest.update(relative_path.encode("utf-8"))
        digest.update(path.read_bytes())

    return digest.hexdigest()


class ContinuousMonitor:
    """Continuously monitor a repository and record scan results."""

    def __init__(
        self,
        repository_path: str,
        interval_seconds: int = 300,
        max_cycles: int | None = None,
    ):
        self.repository = Path(repository_path).resolve()
        self.interval_seconds = interval_seconds
        self.max_cycles = max_cycles
        self.state_path = self.repository / "logs" / "monitor_state.json"
        self.log_path = self.repository / "logs" / "monitor_events.jsonl"
        self.stop_event = threading.Event()

        if interval_seconds < 1:
            raise ValueError("Interval must be at least one second.")

        if max_cycles is not None and max_cycles < 1:
            raise ValueError("Maximum cycles must be positive.")

        if not self.repository.is_dir():
            raise ValueError("Repository directory does not exist.")

        (self.repository / "logs").mkdir(exist_ok=True)

        self.state = self.load_state()

    def load_state(self) -> dict:
        """Load previously persisted monitoring state."""

        if not self.state_path.exists():
            return {
                "last_successful_hash": None,
                "last_successful_scan": None,
                "completed_cycles": 0,
            }

        try:
            return json.loads(
                self.state_path.read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError) as error:
            raise RuntimeError(
                "Monitoring state is unreadable. "
                "Preserve the file and investigate before restarting."
            ) from error

    def save_state(self) -> None:
        """Persist state atomically."""

        temporary_path = self.state_path.with_suffix(".tmp")

        temporary_path.write_text(
            json.dumps(self.state, indent=2),
            encoding="utf-8",
        )

        os.replace(temporary_path, self.state_path)

    def record_event(self, event: dict) -> None:
        """Append a timestamped JSON event."""

        event["timestamp"] = utc_now()

        with self.log_path.open("a", encoding="utf-8") as log_file:
            log_file.write(json.dumps(event) + "\n")

    def run_cycle(self) -> dict:
        """Run one monitoring cycle."""

        current_hash = calculate_repository_hash(self.repository)

        if current_hash == self.state["last_successful_hash"]:
            result = {
                "status": "unchanged",
                "repository_hash": current_hash,
            }
            self.record_event(result)
            return result

        result = run_quality_workflow(
            str(self.repository),
            include_omega_review=True,
        )

        omega_review = result.get("omega_review", {})

        if (
            result.get("workflow", {}).get("status") != "completed"
            or omega_review.get("status") != "completed"
            or not omega_review.get("structured")
        ):
            raise RuntimeError(
                "Quality workflow or Omega review did not complete "
                "successfully."
            )

        self.state["last_successful_hash"] = current_hash
        self.state["last_successful_scan"] = utc_now()
        self.state["completed_cycles"] += 1
        self.save_state()

        event = {
            "status": "completed",
            "repository_hash": current_hash,
            "issues": result["scan_summary"]["total_issues"],
            "omega_status": omega_review["status"],
        }

        self.record_event(event)
        return event

    def request_stop(self, signum=None, frame=None) -> None:
        """Request a graceful shutdown."""
        self.stop_event.set()

    def run(self) -> None:
        """Run monitoring cycles until stopped or the limit is reached."""

        cycles = 0

        logging.info("NightOwl continuous monitoring started.")

        while not self.stop_event.is_set():
            try:
                result = self.run_cycle()
                logging.info("Monitoring cycle: %s", result["status"])

            except Exception as error:
                logging.exception("Monitoring cycle failed.")
                self.record_event({
                    "status": "failed",
                    "error": str(error),
                })

            cycles += 1

            if self.max_cycles is not None and cycles >= self.max_cycles:
                break

            self.stop_event.wait(self.interval_seconds)

        logging.info("NightOwl monitoring stopped.")