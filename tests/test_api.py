import subprocess
from unittest.mock import patch

from fastapi.testclient import TestClient

from src.main import app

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