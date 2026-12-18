
import re
import subprocess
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
        "cmd.exe", "/d", "/c", OMEGA_CLI,
        "agents", "run", task,
        "--model", DEFAULT_MODEL,
        "--workspace", str(workspace),
        "--no-browser",
        "--approval", "deny",
        "--max-turns", "4",
        "--max-model-calls", "4",
        "--max-tool-calls", "4",
        "--timeout-ms", str(timeout_seconds * 1000),
    ]

    if session_id:
        command.extend(["--session", session_id])

    return command


def decode_process_output(value: str | bytes | None) -> str:
    """Convert process output into text safely."""

    if isinstance(value, bytes):
        return value.decode(errors="replace")

    return value or ""
def format_omega_result(result: subprocess.CompletedProcess) -> dict:
    """Normalize a completed Omega process result."""

    output = "\n".join(
        part for part in (result.stdout, result.stderr) if part
    )

    session_match = re.search(
        r"session ([0-9a-fA-F-]{36}) persisted",
        output,
    )

    return {
        "status": "completed" if result.returncode == 0 else "failed",
        "exit_code": result.returncode,
        "output": output[-12000:],
        "session_id": session_match.group(1) if session_match else None,
    }

def execute_omega_command(
    command: list[str],
    workspace: Path,
    timeout_seconds: int,
) -> dict:
    """Execute Omega and normalize its result."""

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
            "session_id": None,
        }

    except FileNotFoundError:
        return {
            "status": "unavailable",
            "exit_code": None,
            "output": "Omega CLI was not found.",
            "session_id": None,
        }

    return format_omega_result(result)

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
        task, workspace_path, session_id, timeout_seconds
    )

    return execute_omega_command(
        command, workspace_path, timeout_seconds
    )
