
import subprocess

from src.agents.omega_agent import run_omega_review


def test_rejects_empty_task():
    import pytest

    with pytest.raises(ValueError, match="cannot be empty"):
        run_omega_review("", ".")


def test_rejects_invalid_workspace():
    import pytest

    with pytest.raises(ValueError, match="valid directory"):
        run_omega_review("Review code", "missing-workspace")


def test_handles_missing_omega_cli(monkeypatch, tmp_path):
    def fake_run(*args, **kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(subprocess, "run", fake_run)

    result = run_omega_review("Review code", str(tmp_path))

    assert result["status"] == "unavailable"
    assert result["exit_code"] is None


def test_handles_successful_omega_run(monkeypatch, tmp_path):
    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(
            args=args,
            returncode=0,
            stdout="Review completed successfully.",
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", fake_run)

    result = run_omega_review("Review code", str(tmp_path))

    assert result["status"] == "completed"
    assert result["exit_code"] == 0
    assert "Review completed successfully." in result["output"]
