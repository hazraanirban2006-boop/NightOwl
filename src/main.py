
import json
import os
import subprocess
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from src.monitoring.manager import monitoring_manager
from src.quality.scanner import scan_repository
from src.reporting.report import generate_quality_report


FRONTEND_DIR = Path(__file__).resolve().parents[1] / "frontend"

app = FastAPI(
    title="NightOwl",
    description="Autonomous Code Quality Engineer",
    version="0.1.0",
)

app.mount("/ui", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="ui")


class ScanRequest(BaseModel):
    repository_path: str = Field(
        min_length=1,
        description="Absolute path to a local Git repository",
    )


class MonitorStartRequest(BaseModel):
    repository_path: str = Field(
        min_length=1,
        description="Absolute path to a local Git repository",
    )
    interval_seconds: int = Field(
        default=300,
        ge=1,
        le=86400,
        description="Seconds between monitoring cycles",
    )
    review_interval_seconds: int = Field(
        default=1800,
        ge=1,
        le=86400,
        description="Seconds between scheduled Omega reviews",
    )


def _dashboard_repository() -> Path:
    """Resolve the repository whose monitor evidence belongs on the dashboard."""
    configured = (
        monitoring_manager.repository_path
        or os.environ.get("NIGHTOWL_REPOSITORY_PATH")
        or str(Path.cwd())
    )
    return Path(configured).expanduser().resolve()


def _summarize_monitor_event(event: dict) -> dict:
    """Return dashboard-safe cycle metadata without raw prompts or source bodies."""
    sonarqube = event.get("sonarqube_evidence")
    if not isinstance(sonarqube, dict):
        sonarqube = {}
    omega_evidence = event.get("omega_evidence")
    if not isinstance(omega_evidence, dict):
        omega_evidence = {}
    omega_review = omega_evidence.get("review")
    if not isinstance(omega_review, dict):
        omega_review = {}
    failure_details = event.get("workflow_failure_details")
    if not isinstance(failure_details, dict):
        failure_details = {}
    return {
        "timestamp": event.get("timestamp"),
        "status": event.get("status"),
        "cycle_id": event.get("cycle_id"),
        "cycle_started_at": event.get("cycle_started_at"),
        "cycle_finished_at": event.get("cycle_finished_at"),
        "review_reason": event.get("review_reason"),
        "workflow_status": event.get("workflow_status"),
        "workflow_failed_stage": event.get("workflow_failed_stage"),
        "workflow_failure_details": failure_details,
        "error": event.get("error"),
        "issues": event.get("issues"),
        "tirion_status": event.get("tirion_status"),
        "tirion_exit_code": event.get("tirion_exit_code"),
        "tirion_source_handoff_evidence": event.get(
            "tirion_source_handoff_evidence"
        ),
        "tirion_error": event.get("tirion_error"),
        "omega_status": event.get("omega_status"),
        "omega_exit_code": event.get("omega_exit_code"),
        "omega_structured": event.get("omega_structured"),
        "omega_error": event.get("omega_error"),
        "omega_parse_error": event.get("omega_parse_error"),
        "omega_review_summary": omega_review.get("summary"),
        "sonarqube_status": sonarqube.get("status"),
        "sonarqube_exit_code": sonarqube.get("exit_code"),
        "sonarqube_quality_gate": sonarqube.get("quality_gate_status"),
        "sonarqube_revision": sonarqube.get("revision"),
    }


@app.get("/api/monitor/history")
def monitoring_history(limit: int = Query(default=50, ge=1, le=500)):
    """Expose real monitor state and recent timestamped audit events."""
    repository = _dashboard_repository()
    logs_dir = repository / "logs"
    state = None
    state_path = logs_dir / "monitor_state.json"
    if state_path.is_file():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            state = None

    events = []
    events_path = logs_dir / "monitor_events.jsonl"
    if events_path.is_file():
        try:
            lines = events_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        for line in lines:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict):
                events.append(_summarize_monitor_event(event))

    return {
        "repository": str(repository),
        "monitor": monitoring_manager.get_status(),
        "state": state,
        "events": events[-limit:],
        "event_count": len(events),
    }


@app.get("/")
def root():
    return {
        "project": "NightOwl",
        "message": "Autonomous Code Quality Engineer",
        "status": "running",
    }


@app.get("/health")
def health_check():
    return {
        "status": "healthy",
        "service": "nightowl-api",
    }


@app.post("/scan")
def scan_repository_endpoint(request: ScanRequest):
    try:
        scan_result = scan_repository(request.repository_path)
        return generate_quality_report(scan_result)

    except ValueError as error:
        raise HTTPException(
            status_code=400,
            detail=str(error),
        ) from error

    except subprocess.TimeoutExpired as error:
        raise HTTPException(
            status_code=504,
            detail="Repository validation timed out.",
        ) from error


@app.post("/monitor/start")
def start_monitoring(request: MonitorStartRequest):
    try:
        return monitoring_manager.start(
            repository_path=request.repository_path,
            interval_seconds=request.interval_seconds,
            review_interval_seconds=request.review_interval_seconds,
        )

    except ValueError as error:
        raise HTTPException(
            status_code=400,
            detail=str(error),
        ) from error


@app.get("/monitor/status")
def monitoring_status():
    return monitoring_manager.get_status()


@app.post("/monitor/stop")
def stop_monitoring():
    return monitoring_manager.stop()
