
import os
import re
import shutil
import subprocess
import time
from pathlib import Path


DEFAULT_MODEL = "ollama:qwen2.5:3b"
DEFAULT_TIMEOUT = 180
OMEGA_CLI: str | None = None
MAX_WINDOWS_COMMAND_LINE_CHARS = 32_000


def _resolve_omega_executable(cli_path: str | None = None) -> Path:
    """Find Omega from an explicit path or the cross-platform PATH lookup."""
    configured = cli_path or OMEGA_CLI
    if configured:
        configured_path = Path(configured).expanduser()
        if configured_path.is_file():
            return configured_path
        discovered = shutil.which(configured)
        if discovered:
            return Path(discovered)
        raise FileNotFoundError(
            f"Configured Omega CLI was not found: {configured!r}; "
            "install Omega and ensure the 'omega' executable is on PATH."
        )

    discovered = (
        shutil.which("omega")
        or shutil.which("omega.cmd")
        or shutil.which("omega.exe")
    )
    if not discovered:
        raise FileNotFoundError(
            "Omega CLI was not found on PATH; install Omega and ensure the "
            "'omega' executable (or 'omega.cmd' on Windows) is available on PATH."
        )
    return Path(discovered)


def resolve_omega_command_prefix(cli_path: str | None = None) -> list[str]:
    """Launch Omega via Node directly when available to bypass cmd.exe limits."""
    omega_path = _resolve_omega_executable(cli_path)
    if omega_path.suffix.lower() in {".cmd", ".bat"}:
        launcher = (
            omega_path.parent
            / "node_modules"
            / "@future-agi"
            / "omega"
            / "omega-launch.cjs"
        )
        sibling_node = omega_path.parent / "node.exe"
        node_executable = (
            str(sibling_node) if sibling_node.is_file() else shutil.which("node")
        )
        if node_executable and launcher.is_file():
            return [node_executable, str(launcher)]
        return ["cmd.exe", "/d", "/c", str(omega_path)]
    if omega_path.suffix.lower() in {".cjs", ".mjs", ".js"}:
        node_executable = shutil.which("node")
        if node_executable:
            return [node_executable, str(omega_path)]
    return [str(omega_path)]


def _validate_command_line_length(command: list[str]) -> None:
    """Fail loudly if the rendered Windows command line approaches CreateProcessW limits."""
    if os.name != "nt":
        return
    if command[0].lower().endswith("cmd.exe"):
        limit = 8_000
    else:
        limit = MAX_WINDOWS_COMMAND_LINE_CHARS
    rendered = subprocess.list2cmdline(command)
    utf16_units = len(rendered.encode("utf-16-le")) // 2
    if utf16_units > limit:
        raise ValueError(
            f"Omega command line exceeds safe Windows length limit "
            f"({utf16_units} > {limit} UTF-16 code units)."
        )


def build_omega_command(
    task: str,
    workspace: Path,
    session_id: str | None,
    timeout_seconds: int,
) -> list[str]:
    """Build a bounded, no-tools Omega CLI command for inline-source review."""

    command = [
        *resolve_omega_command_prefix(),
        "agents",
        "run",
        task,
        "--model",
        DEFAULT_MODEL,
        "--workspace",
        str(workspace),
        "--no-browser",
        "--no-compact",
        "--no-memory",
        "--approval",
        "deny",
        "--max-turns",
        "1",
        "--max-model-calls",
        "1",
        "--max-tool-calls",
        "0",
        "--timeout-ms",
        str(timeout_seconds * 1000),
    ]

    if session_id:
        command.extend(["--session", session_id])

    _validate_command_line_length(command)
    return command


def decode_process_output(value: str | bytes | None) -> str:
    """Convert process output into text safely."""

    if isinstance(value, bytes):
        return value.decode(errors="replace")

    return value or ""


def extract_session_id(output: str) -> str | None:
    """Extract a persisted Omega session ID from CLI output."""

    patterns = [
        r"session ([0-9a-fA-F-]{36}) persisted",
        r"session_id[\"']?\s*[:=]\s*[\"']([0-9a-fA-F-]{36})",
    ]

    for pattern in patterns:
        match = re.search(pattern, output, re.IGNORECASE)
        if match:
            return match.group(1)

    return None


def format_omega_result(
    result: subprocess.CompletedProcess,
    duration_ms: int = 0,
) -> dict:
    """Normalize a completed Omega process result."""

    output = "\n".join(
        part for part in (result.stdout, result.stderr) if part
    )

    return {
        "status": "completed" if result.returncode == 0 else "failed",
        "exit_code": result.returncode,
        "output": output[-12000:],
        "session_id": extract_session_id(output),
        "duration_ms": duration_ms,
    }


def execute_omega_command(
    command: list[str],
    workspace: Path,
    timeout_seconds: int,
) -> dict:
    """Execute Omega and normalize its result."""

    started = time.monotonic()

    try:
        result = subprocess.run(
            command,
            cwd=str(workspace),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds + 15,
            check=False,
        )

    except subprocess.TimeoutExpired as error:
        output = (
            decode_process_output(error.stdout)
            + "\n"
            + decode_process_output(error.stderr)
        )

        return {
            "status": "timed_out",
            "exit_code": None,
            "output": output[-12000:],
            "session_id": extract_session_id(output),
            "duration_ms": round(
                (time.monotonic() - started) * 1000
            ),
        }

    except FileNotFoundError:
        return {
            "status": "unavailable",
            "exit_code": None,
            "output": (
                "Omega CLI could not be started; install Omega and ensure the "
                "'omega' executable is available on PATH."
            ),
            "session_id": None,
            "duration_ms": round(
                (time.monotonic() - started) * 1000
            ),
        }

    duration_ms = round((time.monotonic() - started) * 1000)

    return format_omega_result(result, duration_ms)


def run_omega_review(
    task: str,
    workspace: str,
    session_id: str | None = None,
    timeout_seconds: int = DEFAULT_TIMEOUT,
) -> dict:
    """Run a bounded, read-only Omega agent task."""

    if not task.strip():
        raise ValueError("Omega task cannot be empty.")

    workspace_path = Path(workspace).expanduser().resolve()

    if not workspace_path.is_dir():
        raise ValueError("Omega workspace is not a valid directory.")

    started = time.monotonic()
    try:
        command = build_omega_command(
            task,
            workspace_path,
            session_id,
            timeout_seconds,
        )
    except FileNotFoundError as error:
        return {
            "status": "unavailable",
            "exit_code": None,
            "output": str(error),
            "session_id": None,
            "duration_ms": round(
                (time.monotonic() - started) * 1000
            ),
        }

    return execute_omega_command(
        command,
        workspace_path,
        timeout_seconds,
    )
