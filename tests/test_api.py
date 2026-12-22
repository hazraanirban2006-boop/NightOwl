import json
import subprocess
from unittest.mock import patch

from fastapi.testclient import TestClient

from src.main import app
from src.monitoring.manager import monitoring_manager


client = TestClient(app)


def test_root_endpoint():
    response = client.get("/")

    assert response.status_code == 200
    assert response.json()["project"] == "NightOwl"
    assert response.json()["status"] == "running"


def test_health_endpoint():
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "healthy"


def test_scan_rejects_invalid_path():
    response = client.post(
        "/scan",
        json={"repository_path": "Z:/definitely-not-a-real-folder"},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == (
        "The supplied path is not a valid directory."
    )


def test_scan_rejects_missing_repository_path():
    response = client.post(
        "/scan",
        json={},
    )

    assert response.status_code == 422
    

def test_scan_handles_timeout():
    with patch(
        "src.main.scan_repository",
        side_effect=subprocess.TimeoutExpired(
            cmd="git",
            timeout=5,
        ),
    ):
        response = client.post(
            "/scan",
            json={"repository_path": "C:/fake/repository"},
        )

    assert response.status_code == 504
    assert response.json()["detail"] == (
        "Repository validation timed out."
    )



def test_monitor_history_endpoint_summarizes_real_events(tmp_path, monkeypatch):
    logs = tmp_path / "logs"
    logs.mkdir()
    event = {
        "timestamp": "2026-12-21T10:00:02+00:00",
        "status": "completed",
        "cycle_id": "cycle-dashboard-1",
        "workflow_status": "completed",
        "tirion_status": "completed",
        "tirion_exit_code": 0,
        "tirion_source_handoff_evidence": True,
        "omega_status": "completed",
        "omega_exit_code": 0,
        "omega_structured": True,
        "omega_evidence": {
            "review": {"summary": "No concrete correctness defect found."}
        },
        "sonarqube_evidence": {
            "status": "completed",
            "exit_code": 0,
            "quality_gate_status": "PASSED",
            "revision": "a" * 40,
        },
        "tirion_raw_output": "large private prompt should not be exposed",
    }
    (logs / "monitor_events.jsonl").write_text(
        json.dumps(event) + "\nnot-json\n", encoding="utf-8"
    )
    (logs / "monitor_state.json").write_text(
        json.dumps({"completed_cycles": 1}), encoding="utf-8"
    )
    monkeypatch.setattr(monitoring_manager, "repository_path", str(tmp_path))

    response = client.get("/api/monitor/history?limit=10")

    assert response.status_code == 200
    body = response.json()
    assert body["repository"] == str(tmp_path.resolve())
    assert body["event_count"] == 1
    assert body["state"]["completed_cycles"] == 1
    summary = body["events"][0]
    assert summary["cycle_id"] == "cycle-dashboard-1"
    assert summary["tirion_status"] == "completed"
    assert summary["tirion_source_handoff_evidence"] is True
    assert summary["omega_review_summary"] == "No concrete correctness defect found."
    assert summary["sonarqube_quality_gate"] == "PASSED"
    assert "tirion_raw_output" not in summary


def test_dashboard_frontend_is_served():
    response = client.get("/ui/")
    assert response.status_code == 200
    assert "NightOwl" in response.text
    assert "/ui/app.js" in response.text


def test_monitor_status_endpoint():
    client = TestClient(app)

    response = client.get("/monitor/status")

    assert response.status_code == 200
    assert "status" in response.json()


def test_monitor_start_endpoint(monkeypatch, tmp_path):
    client = TestClient(app)

    def fake_start(
        repository_path,
        interval_seconds=300,
        review_interval_seconds=1800,
    ):
        return {
            "status": "running",
            "repository": repository_path,
            "interval_seconds": interval_seconds,
            "review_interval_seconds": review_interval_seconds,
        }

    monkeypatch.setattr(
        monitoring_manager,
        "start",
        fake_start,
    )

    response = client.post(
        "/monitor/start",
        json={
            "repository_path": str(tmp_path),
            "interval_seconds": 300,
        },
    )

    assert response.status_code == 200
    assert response.json()["status"] == "running"


def test_monitor_stop_endpoint(monkeypatch):
    client = TestClient(app)

    def fake_stop():
        return {"status": "stopping"}

    monkeypatch.setattr(
        monitoring_manager,
        "stop",
        fake_stop,
    )

    response = client.post("/monitor/stop")

    assert response.status_code == 200
    assert response.json()["status"] == "stopping"
