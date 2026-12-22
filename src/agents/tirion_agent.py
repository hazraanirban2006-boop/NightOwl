"""Bounded Tirion review using source supplied inline on stdin.

Repository reads happen in NightOwl before Tirion starts. The adapter records
the exact UTF-8 content and its digest, then sends that content with
``--prompt -``. Tirion receives no workspace tools, so this handoff must never
be described as an independently audited workspace read.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from src.agents.evidence import (
    calculate_source_manifest_digest,
    is_repository_relative_path,
)


TIRION_CLI = os.environ.get("TIRION_CLI")
DEFAULT_TIMEOUT = 360
PROCESS_SHUTDOWN_GRACE_SECONDS = 15
CONFIG_PREFLIGHT_TIMEOUT_SECONDS = 5
MAX_INLINE_SOURCE_BYTES = 8_192
DEFAULT_MODEL = "qwen2.5-coder:3b"
SESSION_BANNER = re.compile(r"\btirion: session ([A-Za-z0-9_-]{8,128})\b")


def utc_now() -> str:
    """Return a timezone-aware timestamp for execution evidence."""
    return datetime.now(timezone.utc).isoformat()


def decode_process_output(value: str | bytes | None) -> str:
    """Decode captured CLI streams without losing diagnostic bytes."""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value or ""


def extract_result_json(output: str) -> dict | None:
    """Extract Tirion's aggregate result JSON from stdout only."""
    decoder = json.JSONDecoder()
    for index, character in enumerate(output):
        if character != "{":
            continue
        try:
            result, _ = decoder.raw_decode(output[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(result, dict) and "schema_version" in result:
            return result
    return None


def extract_session_banner(stderr: str) -> str | None:
    """Return a session ID explicitly printed by Tirion, if available."""
    match = SESSION_BANNER.search(stderr)
    return match.group(1) if match else None


def resolve_tirion_cli() -> str:
    """Find Tirion from explicit configuration, PATH, or standard Windows install."""
    configured = os.environ.get("TIRION_CLI")
    if configured:
        resolved = shutil.which(configured) or configured
        if Path(resolved).is_file():
            return str(Path(resolved).resolve())
        raise FileNotFoundError("TIRION_CLI is configured but does not identify a file.")

    discovered = shutil.which("tirion") or shutil.which("tirion.exe")
    if discovered:
        return str(Path(discovered).resolve())

    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidate = Path(local_app_data) / "Programs" / "tirion" / "tirion.exe"
        if candidate.is_file():
            return str(candidate.resolve())
    raise FileNotFoundError(
        "Tirion CLI was not found on PATH or in the standard LOCALAPPDATA installation; "
        "set TIRION_CLI to its executable path."
    )


def build_tirion_command(timeout_seconds: int, cli_path: str | None = None) -> list[str]:
    """Build a non-interactive, local-model, no-tools Tirion invocation."""
    return [
        cli_path or resolve_tirion_cli(),
        "--mode", "ask",
        "--deny-tool", "*",
        "--max-model-requests", "1",
        "--no-subagents",
        "--max-output-tokens", "768",
        "--format", "result-json",
        "--timeout", str(timeout_seconds),
        "--prompt-permission-mode", "fail-on-ask",
        "--prompt", "-",
    ]


def build_source_manifest(workspace: str | Path, requested_files: list[str]) -> list[dict]:
    """Read requested repository files and record exact UTF-8 content/digests."""
    if not isinstance(requested_files, list) or not requested_files:
        raise ValueError("At least one repository-relative source file is required.")
    if any(not is_repository_relative_path(path) for path in requested_files):
        raise ValueError("Requested source paths must be repository-relative POSIX paths.")
    if len(requested_files) != len(set(requested_files)):
        raise ValueError("Requested source paths contain duplicates.")

    root = Path(workspace).expanduser().resolve()
    if not root.is_dir():
        raise ValueError("Tirion workspace is not a valid directory.")

    manifest = []
    total_bytes = 0
    for relative_path in requested_files:
        candidate = root.joinpath(*relative_path.split("/"))
        cursor = root
        for part in relative_path.split("/"):
            cursor = cursor / part
            if cursor.is_symlink():
                raise ValueError(f"Requested source path traverses a symlink: {relative_path}")

        resolved = candidate.resolve(strict=True)
        try:
            resolved.relative_to(root)
        except ValueError as error:
            raise ValueError(f"Requested source path escapes the workspace: {relative_path}") from error
        if not resolved.is_file():
            raise ValueError(f"Requested source path is not a regular file: {relative_path}")

        raw_content = resolved.read_bytes()
        total_bytes += len(raw_content)
        if total_bytes > MAX_INLINE_SOURCE_BYTES:
            raise ValueError(
                f"Requested sources exceed the {MAX_INLINE_SOURCE_BYTES}-byte inline review limit."
            )
        try:
            content = raw_content.decode("utf-8")
        except UnicodeDecodeError as error:
            raise ValueError(f"Requested source is not UTF-8: {relative_path}") from error

        manifest.append({
            "path": relative_path,
            "sha256": hashlib.sha256(raw_content).hexdigest(),
            "content": content,
        })
    return manifest


def format_source_manifest(source_manifest: list[dict]) -> list[str]:
    """Format verified source manifest entries as safely fenced prompt sections."""
    sections = []
    for item in source_manifest:
        content = item["content"]
        longest_backtick_run = max(
            (len(match.group(0)) for match in re.finditer(r"`+", content)),
            default=0,
        )
        fence = "`" * max(3, longest_backtick_run + 1)
        language = Path(item["path"]).suffix.lstrip(".") or "text"
        suffix = "" if content.endswith(("\n", "\r")) else "\n"
        sections.append(
            f"Repository path: {item['path']}\n"
            f"SHA-256: {item['sha256']}\n"
            f"{fence}{language}\n{content}{suffix}{fence}"
        )
    return sections


def build_inline_prompt(task: str, source_manifest: list[dict]) -> str:
    """Include each source's complete content in the stdin prompt."""
    sections = [
        task.strip(),
        "Review only the inline source content below. Do not use tools or access the workspace. "
        "Do not modify files or invent findings. Cite exact source line numbers for genuine issues; "
        "otherwise state that no clear issue was found.",
        *format_source_manifest(source_manifest),
    ]
    return "\n\n".join(sections)


def _accepted_task_request(result: dict) -> dict | None:
    """Normalize Tirion's runtime evidence for its accepted review request."""
    usage = result.get("usage")
    turn = usage.get("turn") if isinstance(usage, dict) else None
    requests = turn.get("provider_requests") if isinstance(turn, dict) else None
    if not isinstance(requests, list):
        return None

    task_requests = [
        request for request in requests
        if isinstance(request, dict) and request.get("lane") == "task"
    ]
    if len(task_requests) != 1:
        return None
    request = task_requests[0]
    if request.get("response_accepted") is not True or request.get("settlement") != "settled":
        return None
    provider = request.get("requested_provider")
    profile = request.get("provider_profile")
    model = request.get("requested_model")
    if (provider, profile, model) != ("ollama", "ollama", DEFAULT_MODEL):
        return None
    return {
        "lane": "task",
        "request_count": 1,
        "provider": provider,
        "provider_profile": profile,
        "model": model,
        "response_accepted": True,
        "settlement": "settled",
        "input_tokens": request.get("input_tokens"),
        "output_tokens": request.get("output_tokens"),
    }


def _toml_section_value(config_text: str, section: str, key: str) -> str | None:
    """Read one simple string assignment from Tirion's redacted TOML dump."""
    current_section = ""
    assignment = re.compile(rf'^\s*{re.escape(key)}\s*=\s*"([^"]*)"\s*(?:#.*)?$')
    for line in config_text.splitlines():
        section_match = re.match(r"^\s*\[([^]]+)\]\s*$", line)
        if section_match:
            current_section = section_match.group(1)
            continue
        if current_section == section:
            match = assignment.match(line)
            if match:
                return match.group(1)
    return None


def _local_route_error(config_text: str) -> str | None:
    """Fail closed unless Tirion's effective default route is local Ollama."""
    provider = re.search(
        r"^#\s*provider\s*=\s*([^\s]+)\s+\(resolved;",
        config_text,
        re.MULTILINE,
    )
    if provider is None or provider.group(1) != "ollama":
        return "Tirion effective provider could not be verified as local Ollama."
    utility_model = _toml_section_value(
        config_text, "provider_profiles.ollama", "default_utility_base_model"
    )
    if utility_model != DEFAULT_MODEL:
        return "Tirion Ollama utility model is not qwen2.5-coder:3b."
    for role in ("ask", "utility"):
        route = _toml_section_value(config_text, "roles", role)
        if route is not None and route != f"ollama/{DEFAULT_MODEL}":
            return f"Tirion {role} role is configured outside local Ollama qwen2.5-coder:3b."
    return None


def _preflight_local_route(workspace: Path, cli_path: str) -> str | None:
    """Read effective Tirion configuration without starting a model request."""
    try:
        process = subprocess.run(
            [cli_path, "config", "dump"],
            cwd=str(workspace),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=CONFIG_PREFLIGHT_TIMEOUT_SECONDS,
            check=False,
        )
    except FileNotFoundError:
        return "Tirion CLI executable was not found during local-route preflight."
    except subprocess.TimeoutExpired:
        return "Tirion local-route preflight exceeded its bounded timeout."
    if process.returncode != 0:
        details = decode_process_output(process.stderr).strip()
        return "Tirion local-route preflight failed" + (f": {details}" if details else ".")
    return _local_route_error(decode_process_output(process.stdout))


def _empty_evidence(
    status: str,
    requested_files: list[str],
    started_at: str,
    finished_at: str,
    duration_ms: int,
    *,
    session_id: str | None = None,
    exit_code: int | None = None,
    source_manifest: list[dict] | None = None,
    task_request: dict | None = None,
    review_text: str = "",
) -> dict:
    manifest = source_manifest or []
    return {
        "status": status,
        "session_id": session_id,
        "exit_code": exit_code,
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_ms": duration_ms,
        "requested_files": list(requested_files),
        "source_manifest": manifest,
        "handoff": {
            "transport": "stdin",
            "prompt_option": "--prompt -",
            "manifest_sha256": calculate_source_manifest_digest(manifest),
        } if manifest else None,
        "task_request": task_request,
        "review": {"status": "completed" if review_text.strip() else "missing", "text": review_text},
    }


def run_tirion_task(
    task: str,
    workspace: str,
    requested_files: list[str],
    timeout_seconds: int = DEFAULT_TIMEOUT,
) -> dict:
    """Run a bounded Tirion review of exact source content supplied on stdin."""
    if not isinstance(task, str) or not task.strip():
        raise ValueError("Tirion task cannot be empty.")
    if type(timeout_seconds) is not int or timeout_seconds < 1:
        raise ValueError("Timeout must be a positive integer.")

    source_manifest = build_source_manifest(workspace, requested_files)
    prompt = build_inline_prompt(task, source_manifest)
    prompt_bytes = prompt.encode("utf-8")
    started_at = utc_now()
    started = time.monotonic()

    try:
        cli_path = resolve_tirion_cli()
    except FileNotFoundError as error:
        finished_at = utc_now()
        duration_ms = round((time.monotonic() - started) * 1000)
        evidence = _empty_evidence(
            "unavailable", requested_files, started_at, finished_at, duration_ms,
            source_manifest=source_manifest,
        )
        return {
            "status": "unavailable", "exit_code": None, "session_id": None,
            "duration_ms": duration_ms, "started_at": started_at,
            "finished_at": finished_at, "outcome": {"status": "unavailable"},
            "review_text": "", "task_request": None, "source_manifest": source_manifest,
            "requested_files": list(requested_files), "evidence": evidence,
            "error": str(error), "stdout": "", "stderr": "", "output": "",
        }
    command = build_tirion_command(timeout_seconds, cli_path)

    route_error = _preflight_local_route(Path(workspace).expanduser().resolve(), cli_path)
    if route_error:
        finished_at = utc_now()
        duration_ms = round((time.monotonic() - started) * 1000)
        evidence = _empty_evidence(
            "blocked", requested_files, started_at, finished_at, duration_ms,
            source_manifest=source_manifest,
        )
        return {
            "status": "blocked", "exit_code": None, "session_id": None,
            "duration_ms": duration_ms, "started_at": started_at,
            "finished_at": finished_at, "outcome": {"status": "blocked"},
            "review_text": "", "task_request": None, "source_manifest": source_manifest,
            "requested_files": list(requested_files), "evidence": evidence,
            "error": route_error, "stdout": "", "stderr": "", "output": "",
        }

    try:
        process = subprocess.run(
            command,
            cwd=str(Path(workspace).expanduser().resolve()),
            input=prompt_bytes,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout_seconds + PROCESS_SHUTDOWN_GRACE_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        finished_at = utc_now()
        duration_ms = round((time.monotonic() - started) * 1000)
        stdout = decode_process_output(error.stdout)
        stderr = decode_process_output(error.stderr)
        session_id = extract_session_banner(stderr)
        evidence = _empty_evidence(
            "timed_out", requested_files, started_at, finished_at, duration_ms,
            session_id=session_id, source_manifest=source_manifest,
        )
        return {
            "status": "timed_out", "exit_code": None, "session_id": session_id,
            "duration_ms": duration_ms, "started_at": started_at,
            "finished_at": finished_at, "outcome": {"status": "timed_out"},
            "review_text": "", "task_request": None, "source_manifest": source_manifest,
            "requested_files": list(requested_files), "evidence": evidence,
            "error": "Tirion exceeded the bounded process timeout.",
            "stdout": stdout[-12000:], "stderr": stderr[-12000:],
            "output": (stdout + "\n" + stderr)[-12000:],
        }
    except FileNotFoundError:
        finished_at = utc_now()
        duration_ms = round((time.monotonic() - started) * 1000)
        evidence = _empty_evidence(
            "unavailable", requested_files, started_at, finished_at, duration_ms,
            source_manifest=source_manifest,
        )
        return {
            "status": "unavailable", "exit_code": None, "session_id": None,
            "duration_ms": duration_ms, "started_at": started_at,
            "finished_at": finished_at, "outcome": {"status": "unavailable"},
            "review_text": "", "task_request": None, "source_manifest": source_manifest,
            "requested_files": list(requested_files), "evidence": evidence,
            "error": "Tirion CLI executable was not found.", "stdout": "", "stderr": "", "output": "",
        }

    # subprocess.run has waited for Tirion; now capture its exit code before any
    # parsing or normalization work can affect it. stderr banners are diagnostic only.
    exit_code = process.returncode
    finished_at = utc_now()
    duration_ms = round((time.monotonic() - started) * 1000)
    stdout = decode_process_output(process.stdout)
    stderr = decode_process_output(process.stderr)
    result_json = extract_result_json(stdout)
    banner_session = extract_session_banner(stderr)

    if result_json is None:
        status = "invalid_output" if exit_code == 0 else "failed"
        evidence = _empty_evidence(
            status, requested_files, started_at, finished_at, duration_ms,
            session_id=banner_session, exit_code=exit_code, source_manifest=source_manifest,
        )
        error = "Tirion did not return valid result JSON on stdout."
        return {
            "status": status, "exit_code": exit_code, "session_id": banner_session,
            "duration_ms": duration_ms, "started_at": started_at,
            "finished_at": finished_at, "outcome": None, "review_text": "",
            "task_request": None, "source_manifest": source_manifest,
            "requested_files": list(requested_files), "evidence": evidence,
            "error": error, "stdout": stdout[-12000:], "stderr": stderr[-12000:],
            "output": (stdout + "\n" + stderr)[-12000:], "result_json": None,
        }

    outcome = result_json.get("outcome")
    outcome = outcome if isinstance(outcome, dict) else {}
    session_id = result_json.get("session_id")
    task_request = _accepted_task_request(result_json)
    review_text = result_json.get("final_text")
    review_text = review_text if isinstance(review_text, str) else ""
    status = (
        "completed"
        if type(result_json.get("schema_version")) is int
        and result_json.get("schema_version") == 1
        and exit_code == 0
        and outcome.get("status") == "completed"
        else "failed"
    )
    if status == "completed" and not task_request:
        status = "invalid_output"
    if status == "completed" and not review_text.strip():
        status = "invalid_output"
    if banner_session and session_id != banner_session:
        status = "invalid_output"

    evidence = _empty_evidence(
        status, requested_files, started_at, finished_at, duration_ms,
        session_id=session_id, exit_code=exit_code, source_manifest=source_manifest,
        task_request=task_request, review_text=review_text,
    )
    error = result_json.get("error")
    if status == "invalid_output" and not error:
        error = "Tirion result lacked a consistent session, accepted task request, or usable review."
    elif status == "failed" and not error:
        error = f"Tirion process/outcome did not complete successfully (exit code {exit_code})."

    return {
        "status": status,
        "exit_code": exit_code,
        "session_id": session_id,
        "duration_ms": duration_ms,
        "started_at": started_at,
        "finished_at": finished_at,
        "outcome": outcome,
        "review_text": review_text,
        "task_request": task_request,
        "source_manifest": source_manifest,
        "requested_files": list(requested_files),
        "evidence": evidence,
        "error": error,
        "stdout": stdout[-12000:],
        "stderr": stderr[-12000:],
        "output": (stdout + "\n" + stderr)[-12000:],
        "result_json": result_json,
    }
