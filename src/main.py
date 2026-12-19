
import subprocess

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from src.monitoring.manager import monitoring_manager
from src.quality.scanner import scan_repository
from src.reporting.report import generate_quality_report


app = FastAPI(
    title="NightOwl",
    description="Autonomous Code Quality Engineer",
    version="0.1.0",
)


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
