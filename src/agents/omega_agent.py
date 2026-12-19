
import re
import subprocess
import time
from pathlib import Path


DEFAULT_MODEL = "ollama:qwen2.5:3b"
DEFAULT_TIMEOUT = 180
OMEGA_CLI = "C:\\Users\\ANIRBAN\\AppData\\Roaming\\npm\\omega.cmd"


def build_omega_command(
    task: str,
    workspace: Path,
    session_id: str | None,
    timeout_seconds: int,
) -> list[str]:
    """Build the bounded Omega CLI command."""

    command = [
        "cmd.exe",
        "/d",
        "/c",
        OMEGA_CLI,
        "agents",
        "run",
        task,
        "--model",
        DEFAULT_MODEL,
        "--workspace",
        str(workspace),
        "--no-browser",
        "--approval",
        "deny",
        "--max-turns",
        "4",
        "--max-model-calls",
        "4",
        "--max-tool-calls",
        "4",
        "--timeout-ms",
        str(timeout_seconds * 1000),
    ]

    if session_id:
        command.extend(["--session", session_id])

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
            "output": "Omega CLI was not found.",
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

    command = build_omega_command(
        task,
        workspace_path,
        session_id,
        timeout_seconds,
    )

    return execute_omega_command(
        command,
        workspace_path,
        timeout_seconds,
    )
