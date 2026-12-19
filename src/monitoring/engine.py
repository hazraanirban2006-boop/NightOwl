
import hashlib
import json
import logging
import os
import threading
import uuid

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
    ".py", ".js", ".ts", ".jsx", ".tsx",
    ".json", ".yaml", ".yml", ".toml",
    ".md", ".txt", ".properties", ".ini",
    ".cfg", ".xml", ".html", ".css",
    ".sql", ".java", ".go", ".rs",
    ".cs", ".sh", ".ps1", ".bat",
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
        review_interval_seconds: int = 1800,
    ):
        if review_interval_seconds < 1:
            raise ValueError("Review interval must be at least one second.")

        if interval_seconds < 1:
            raise ValueError("Interval must be at least one second.")

        if max_cycles is not None and max_cycles < 1:
            raise ValueError("Maximum cycles must be positive.")

        self.review_interval_seconds = review_interval_seconds
        self.repository = Path(repository_path).resolve()
        self.interval_seconds = interval_seconds
        self.max_cycles = max_cycles
        self.state_path = self.repository / "logs" / "monitor_state.json"
        self.log_path = self.repository / "logs" / "monitor_events.jsonl"
        self.stop_event = threading.Event()

        if not self.repository.is_dir():
            raise ValueError("Repository directory does not exist.")

        (self.repository / "logs").mkdir(exist_ok=True)
        self.state = self.load_state()

    def load_state(self) -> dict:
        """Load and validate previously persisted monitoring state."""

        default_state = {
            "last_successful_hash": None,
            "last_successful_scan": None,
            "last_successful_review": None,
            "completed_cycles": 0,
        }

        if not self.state_path.exists():
            return default_state

        try:
            state = json.loads(
                self.state_path.read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError) as error:
            raise RuntimeError(
                "Monitoring state is unreadable. "
                "Preserve the file and investigate before restarting."
            ) from error

        if not isinstance(state, dict):
            raise RuntimeError("Monitoring state must be a JSON object.")

        old_schema = {
            "last_successful_hash",
            "last_successful_scan",
            "completed_cycles",
        }

        if set(state) == old_schema:
            state["last_successful_review"] = state["last_successful_scan"]
        elif set(state) != set(default_state):
            raise RuntimeError("Monitoring state has an invalid schema.")

        repository_hash = state["last_successful_hash"]
        last_scan = state["last_successful_scan"]
        completed_cycles = state["completed_cycles"]

        if repository_hash is not None:
            if (
                not isinstance(repository_hash, str)
                or len(repository_hash) != 64
                or any(
                    character not in "0123456789abcdef"
                    for character in repository_hash
                )
            ):
                raise RuntimeError(
                    "Monitoring state contains an invalid hash."
                )

        for timestamp in (last_scan, state["last_successful_review"]):
            if timestamp is not None:
                if not isinstance(timestamp, str):
                    raise RuntimeError(
                        "Monitoring state contains an invalid timestamp."
                    )

                try:
                    parsed_timestamp = datetime.fromisoformat(timestamp)
                except ValueError as error:
                    raise RuntimeError(
                        "Monitoring state contains an invalid timestamp."
                    ) from error

                if parsed_timestamp.tzinfo is None:
                    raise RuntimeError(
                        "Monitoring state timestamps must include a timezone."
                    )

        if (
            not isinstance(completed_cycles, int)
            or isinstance(completed_cycles, bool)
            or completed_cycles < 0
        ):
            raise RuntimeError(
                "Monitoring state contains an invalid cycle count."
            )

        return state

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

        entry = {
            **event,
            "timestamp": utc_now(),
        }

        with self.log_path.open("a", encoding="utf-8") as log_file:
            log_file.write(json.dumps(entry) + "\n")
            log_file.flush()
            os.fsync(log_file.fileno())

    def run_cycle(self) -> dict:
        """Run a scan when the repository changes or a review is due."""

        cycle_id = str(uuid.uuid4())
        cycle_started_at = utc_now()

        current_hash = calculate_repository_hash(self.repository)
        changed = current_hash != self.state["last_successful_hash"]

        last_review = self.state["last_successful_review"]
        review_due = last_review is None

        if last_review is not None:
            last_review_time = datetime.fromisoformat(last_review)
            elapsed = (
                datetime.now(timezone.utc) - last_review_time
            ).total_seconds()
            review_due = elapsed >= self.review_interval_seconds

        if not changed and not review_due:
            event = {
                "status": "heartbeat",
                "cycle_id": cycle_id,
                "cycle_started_at": cycle_started_at,
                "cycle_finished_at": utc_now(),
                "repository_hash": current_hash,
                "omega_review": "not_due",
            }
            self.record_event(event)
            return event

        self.record_event({
            "status": "started",
            "cycle_id": cycle_id,
            "cycle_started_at": cycle_started_at,
            "repository_hash": current_hash,
            "review_reason": "repository_changed" if changed else "scheduled",
        })

        try:
            result = run_quality_workflow(
                str(self.repository),
                include_omega_review=True,
            )

            omega_review = result.get("omega_review", {})

            audit_data = {
                "cycle_id": cycle_id,
                "cycle_started_at": cycle_started_at,
                "cycle_finished_at": utc_now(),
                "repository_hash": current_hash,
                "omega_session_id": omega_review.get("session_id"),
                "omega_exit_code": omega_review.get("exit_code"),
                "omega_duration_ms": omega_review.get("duration_ms"),
                "omega_started_at": omega_review.get("started_at"),
                "omega_finished_at": omega_review.get("finished_at"),
                "omega_status": omega_review.get("status"),
                "omega_structured": omega_review.get("structured", False),
                "omega_parse_error": omega_review.get("parse_error"),
                "review_reason": (
                    "repository_changed" if changed else "scheduled"
                ),
            }

            if (
                result.get("workflow", {}).get("status") != "completed"
                or omega_review.get("status") != "completed"
                or not omega_review.get("structured")
            ):
                raise RuntimeError(
                    "Quality workflow or Omega review did not complete successfully."
                )

            now = utc_now()
            self.state["last_successful_hash"] = current_hash
            self.state["last_successful_scan"] = now
            self.state["last_successful_review"] = now
            self.state["completed_cycles"] += 1

            event = {
                **audit_data,
                "status": "completed",
                "issues": result["scan_summary"]["total_issues"],
            }

            # Record the successful event before updating the checkpoint.
            self.record_event(event)
            self.save_state()

            return event

        except Exception as error:
            failure_event = {
                "status": "failed",
                "cycle_id": cycle_id,
                "cycle_started_at": cycle_started_at,
                "cycle_finished_at": utc_now(),
                "repository_hash": current_hash,
                "error": str(error),
            }

            if "audit_data" in locals():
                failure_event.update(audit_data)

            self.record_event(failure_event)
            raise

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

            except Exception:
                logging.exception("Monitoring cycle failed.")

            cycles += 1

            if self.max_cycles is not None and cycles >= self.max_cycles:
                break

            self.stop_event.wait(self.interval_seconds)

        logging.info("NightOwl monitoring stopped.")
