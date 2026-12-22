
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
    from src.agents import omega_agent

    monkeypatch.setattr(omega_agent, "resolve_omega_command_prefix", lambda: ["omega"])

    def fake_run(*args, **kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(subprocess, "run", fake_run)

    result = run_omega_review("Review code", str(tmp_path))

    assert result["status"] == "unavailable"
    assert result["exit_code"] is None
    assert "Omega CLI could not be started" in result["output"]


def test_handles_successful_omega_run(monkeypatch, tmp_path):
    from src.agents import omega_agent

    monkeypatch.setattr(omega_agent, "resolve_omega_command_prefix", lambda: ["omega"])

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


def test_resolve_omega_command_prefix_discovers_omega_on_path(monkeypatch, tmp_path):
    from src.agents import omega_agent

    omega_executable = tmp_path / "omega"
    omega_executable.write_text("#!/usr/bin/env sh\n", encoding="utf-8")

    monkeypatch.setattr(omega_agent, "OMEGA_CLI", None)
    monkeypatch.setattr(
        omega_agent.shutil,
        "which",
        lambda name: str(omega_executable) if name == "omega" else None,
    )

    assert omega_agent.resolve_omega_command_prefix() == [str(omega_executable)]


def test_reports_actionable_error_when_omega_is_not_on_path(monkeypatch, tmp_path):
    import pytest
    from src.agents import omega_agent

    monkeypatch.setattr(omega_agent, "OMEGA_CLI", None)
    monkeypatch.setattr(omega_agent.shutil, "which", lambda name: None)

    with pytest.raises(FileNotFoundError, match="Omega CLI was not found on PATH"):
        omega_agent.resolve_omega_command_prefix()

    result = run_omega_review("Review code", str(tmp_path))

    assert result["status"] == "unavailable"
    assert result["exit_code"] is None
    assert "Omega CLI was not found on PATH" in result["output"]
    assert "install Omega" in result["output"]


def test_build_omega_command_uses_node_direct_and_disables_tools(monkeypatch, tmp_path):
    from src.agents import omega_agent

    npm_dir = tmp_path / "npm"
    launcher = npm_dir / "node_modules" / "@future-agi" / "omega" / "omega-launch.cjs"
    launcher.parent.mkdir(parents=True)
    launcher.write_text("// launcher", encoding="utf-8")
    omega_cmd = npm_dir / "omega.cmd"
    omega_cmd.write_text("@echo off", encoding="utf-8")

    monkeypatch.setattr(omega_agent, "OMEGA_CLI", str(omega_cmd))
    monkeypatch.setattr(omega_agent.shutil, "which", lambda name: "C:\\Program Files\\nodejs\\node.exe")

    large_task = "Review inline:\n" + ("x" * 9000)
    command = omega_agent.build_omega_command(large_task, tmp_path, None, 360)

    assert command[0] == "C:\\Program Files\\nodejs\\node.exe"
    assert command[1] == str(launcher)
    assert command[2:5] == ["agents", "run", large_task]
    assert "--no-browser" in command
    assert "--no-compact" in command
    assert "--no-memory" in command
    assert command[command.index("--approval") + 1] == "deny"
    assert command[command.index("--max-turns") + 1] == "1"
    assert command[command.index("--max-model-calls") + 1] == "1"
    assert command[command.index("--max-tool-calls") + 1] == "0"
    assert command[command.index("--timeout-ms") + 1] == "360000"


def test_build_omega_command_rejects_oversized_windows_command_line(monkeypatch, tmp_path):
    import pytest
    from src.agents import omega_agent

    monkeypatch.setattr(omega_agent.os, "name", "nt")
    monkeypatch.setattr(omega_agent, "resolve_omega_command_prefix", lambda: ["node.exe", "omega-launch.cjs"])

    huge_task = "x" * (omega_agent.MAX_WINDOWS_COMMAND_LINE_CHARS + 100)
    with pytest.raises(ValueError, match="safe Windows length limit"):
        omega_agent.build_omega_command(huge_task, tmp_path, None, 180)
