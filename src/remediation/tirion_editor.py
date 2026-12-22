"""Bounded Tirion build-mode adapter for one controlled file edit.

The adapter only exposes read/write edit tools to the local Ollama model. It
never claims success from model text: the remediation workflow separately
inspects the real Git diff and verifies tests and SonarQube afterwards.
"""

import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

from src.agents.evidence import is_repository_relative_path
from src.agents.tirion_agent import (
    PROCESS_SHUTDOWN_GRACE_SECONDS,
    _preflight_local_route,
    decode_process_output,
    extract_result_json,
    extract_session_banner,
    format_source_manifest,
    resolve_tirion_cli,
    utc_now,
)
from src.remediation.safety import is_editable_target_path


DEFAULT_REMEDIATION_TIMEOUT = 1800
REMEDIATION_MODEL = "qwen2.5:3b"
MAX_MODEL_REQUESTS = 4
MAX_OUTPUT_TOKENS = 2560
DEFAULT_OLLAMA_NUM_CTX = "16384"
REMEDIATION_INSTRUCTIONS = (
    "You are NightOwl's bounded remediation editor.\n"
    "Only modify the single allowed file path named in the task.\n"
    "Step 1: call the read_slice tool with arguments "
    "{\"path\": \"<allowed file path>\", \"start_line\": 1, "
    "\"end_line\": 5000}. The argument key MUST be exactly `path`, not "
    "`target_file`.\n"
    "Step 2: call the write_file tool with arguments "
    "{\"path\": \"<allowed file path>\", \"content\": \"<complete updated "
    "file content>\"}. The argument keys MUST be exactly `path` and `content`.\n"
    "Copy the original file exactly, keeping its indentation style (spaces, "
    "not tabs), line endings, every function name and signature, and all "
    "existing behavior unchanged except for the single minimal requested "
    "structural edit. Never delete logic, guards, or validation.\n"
    "Never print code or tool calls as plain text.\n"
    "Never modify tests, configuration, credentials, or unrelated files.\n"
    "After the edit succeeds, reply with one short line.\n"
)

_SECRET_ASSIGNMENT = re.compile(
    r'''(?i)((?:authorization\s*[:=]\s*bearer\s+|'''
    r'''(?:api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret|'''
    r'''password|passwd|secret|credential|token)\s*[:=]\s*(?:bearer\s+)?)["']?)'''
    r'''([^\s,;"'}]+)'''
)

_TOKEN_PREFIX = re.compile(
    r'(?i)\b(?:ghp_[A-Za-z0-9_-]{10,}|sk_[A-Za-z0-9_-]{10,}|'
    r'sqa_[A-Za-z0-9_-]{10,}|AKIA[A-Z0-9]{16}|xoxb-[A-Z0-9-]{10,})'
)

_CREDENTIAL_URL = re.compile(
    r'(://[^:/?#]+:)([^@/?#]+)(@)'
)

_SENSITIVE_ENV_MARKERS = ("TOKEN", "SECRET", "PASSWORD", "PASSWD",
                          "CREDENTIAL", "API_KEY", "APIKEY")


def _redact_output(text: str) -> str:
    """Redact secret values from subprocess output before it is persisted.

    Replaces environment variable values whose names look like secrets and
    redacts inline secret assignment patterns. Returns the original text
    unchanged when nothing sensitive is detected.
    """
    if not isinstance(text, str) or not text:
        return text
    output = text
    for name, value in os.environ.items():
        if (
            value
            and len(value) >= 8
            and any(marker in name.upper() for marker in _SENSITIVE_ENV_MARKERS)
        ):
            output = output.replace(value, "[REDACTED]")
    output = _SECRET_ASSIGNMENT.sub(r"\1[REDACTED]", output)
    output = _CREDENTIAL_URL.sub(r"\1[REDACTED]\3", output)
    output = _TOKEN_PREFIX.sub("[REDACTED]", output)
    return output


def build_tirion_remediation_command(
    timeout_seconds: int,
    instructions_path: str,
    cli_path: str | None = None,
) -> list[str]:
    """Build a tightly allowlisted build-mode Tirion command."""
    return [
        cli_path or resolve_tirion_cli(),
        "--mode", "build",
        "--build-base-model", REMEDIATION_MODEL,
        "--access", "workspace",
        "--allow-tool", "read_slice",
        "--allow-tool", "write_file",
        "--deny-tool", "shell",
        "--instructions-file", str(instructions_path),
        "--max-model-requests", str(MAX_MODEL_REQUESTS),
        "--no-subagents",
        "--no-memory-auto-save",
        "--max-output-tokens", str(MAX_OUTPUT_TOKENS),
        "--format", "result-json",
        "--timeout", str(timeout_seconds),
        "--prompt-permission-mode", "fail-on-ask",
        "--ephemeral",
        "--prompt", "-",
    ]


def build_tirion_remediation_prompt(
    finding: dict,
    decision: dict,
    source_manifest: list[dict],
) -> str:
    """Provide the finding, Omega decision, and verified inline source."""
    finding_json = json.dumps({
        "rule_id": finding["rule_id"],
        "file": finding["file"],
        "line": finding["line"],
        "severity": finding["severity"],
        "message": finding["message"],
    }, ensure_ascii=False, indent=2)
    decision_json = json.dumps({
        "summary": decision["summary"],
        "instructions": decision["instructions"],
    }, ensure_ascii=False, indent=2)
    task = (
        f"Allowed target file: {finding['file']}\n"
        "Apply exactly one minimal, behavior-preserving edit that resolves the "
        "finding below. Make the reported function 50 lines or fewer WITHOUT "
        "changing its name, signature, logic, guards, or return values. "
        "Preferred minimal change for NW001: find a multi-line boolean condition "
        "inside the reported function (for example the condition starting with "
        "`if not (isinstance(`) and join its continuation lines onto one single "
        "physical line with the same condition text and logic. Leave every other "
        "line of the file exactly unchanged, including its spaces-based "
        "indentation. Do not remove logic or docstrings and do not reformat "
        "unrelated lines.\n\n"
        "Call read_slice with arguments {\"path\": \"" + finding["file"]
        + "\", \"start_line\": 1, \"end_line\": 5000} so you receive the "
        "complete file. Then call write_file with arguments {\"path\": \""
        + finding["file"]
        + "\", \"content\": \"<complete updated file content>\"} so the "
        "change actually exists on disk. Use exactly those argument keys. Do "
        "not modify any other file. Do not edit tests, configuration, or "
        "credentials. After write_file succeeds, reply with one line "
        "summarizing the change.\n\n"
        f"Finding:\n{finding_json}\n\n"
        f"Omega remediation decision:\n{decision_json}\n\n"
        "Complete verified source of the allowed target file (copy it exactly "
        "apart from the one minimal edit):"
    )
    return "\n\n".join([task, *format_source_manifest(source_manifest)])


def _local_task_requests(result_json: dict) -> list[dict] | None:
    usage = result_json.get("usage")
    turn = usage.get("turn") if isinstance(usage, dict) else None
    requests = turn.get("provider_requests") if isinstance(turn, dict) else None
    if not isinstance(requests, list) or not requests:
        return None
    task_requests = []
    for request in requests:
        if not isinstance(request, dict):
            return None
        if request.get("lane") != "task":
            continue
        if request.get("response_accepted") is not True:
            return None
        if request.get("settlement") != "settled":
            return None
        identity = (
            request.get("requested_provider"),
            request.get("provider_profile"),
            request.get("requested_model"),
        )
        if identity != ("ollama", "ollama", REMEDIATION_MODEL):
            return None
        task_requests.append({
            "provider": "ollama",
            "provider_profile": "ollama",
            "model": REMEDIATION_MODEL,
            "input_tokens": request.get("input_tokens"),
            "output_tokens": request.get("output_tokens"),
        })
    if not task_requests or len(task_requests) > MAX_MODEL_REQUESTS:
        return None
    return task_requests


def _base_evidence(status, target_file, started_at, finished_at, duration_ms,
                   *, session_id=None, exit_code=None, result=None):
    return {
        "status": status,
        "target_file": target_file,
        "session_id": session_id,
        "exit_code": exit_code,
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_ms": duration_ms,
        "task_requests": (result or {}).get("task_requests"),
        "tool_calls": (result or {}).get("tool_calls"),
        "final_text": (result or {}).get("final_text", ""),
    }


def _failed_execution(status, target_file, started_at, started, *, error,
                      session_id=None, exit_code=None, stdout="", stderr=""):
    finished_at = utc_now()
    duration_ms = round((time.monotonic() - started) * 1000)
    evidence = _base_evidence(
        status, target_file, started_at, finished_at, duration_ms,
        session_id=session_id, exit_code=exit_code,
    )
    return {
        "status": status,
        "target_file": target_file,
        "exit_code": exit_code,
        "session_id": session_id,
        "duration_ms": duration_ms,
        "started_at": started_at,
        "finished_at": finished_at,
        "outcome": {"status": status},
        "final_text": "",
        "tool_calls": 0,
        "task_requests": None,
        "evidence": evidence,
        "error": error,
        "stdout": _redact_output(stdout)[-12000:],
        "stderr": _redact_output(stderr)[-12000:],
        "output": _redact_output((stdout + "\n" + stderr))[-12000:],
        "result_json": None,
    }


def _execute_tirion(command, workspace, prompt_bytes, timeout_seconds):
    environment = os.environ.copy()
    environment["OLLAMA_NUM_CTX"] = (
        os.environ.get("NIGHTOWL_REMEDIATION_OLLAMA_NUM_CTX")
        or DEFAULT_OLLAMA_NUM_CTX
    )
    return subprocess.run(
        command,
        cwd=str(workspace),
        env=environment,
        input=prompt_bytes,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout_seconds + PROCESS_SHUTDOWN_GRACE_SECONDS,
        check=False,
    )


def run_tirion_remediation(
    task: str,
    workspace: str,
    target_file: str,
    timeout_seconds: int = DEFAULT_REMEDIATION_TIMEOUT,
) -> dict:
    """Run one bounded build-mode Tirion attempt; never retry automatically."""
    if not isinstance(task, str) or not task.strip():
        raise ValueError("Tirion remediation task cannot be empty.")
    if not is_editable_target_path(target_file):
        raise ValueError("Tirion remediation target is not an editable src/ file.")
    if type(timeout_seconds) is not int or timeout_seconds < 1:
        raise ValueError("Timeout must be a positive integer.")
    workspace_path = Path(workspace).expanduser().resolve()
    started_at = utc_now()
    started = time.monotonic()
    try:
        cli_path = resolve_tirion_cli()
    except FileNotFoundError as error:
        return _failed_execution(
            "unavailable", target_file, started_at, started, error=str(error)
        )
    route_error = _preflight_local_route(workspace_path, cli_path)
    if route_error:
        return _failed_execution(
            "blocked", target_file, started_at, started, error=route_error
        )
    handle, instructions_path = tempfile.mkstemp(
        prefix="nightowl-tirion-", suffix=".txt"
    )
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as instructions_file:
            instructions_file.write(REMEDIATION_INSTRUCTIONS)
        command = build_tirion_remediation_command(
            timeout_seconds, instructions_path, cli_path
        )
        try:
            process = _execute_tirion(
                command, workspace_path, task.encode("utf-8"), timeout_seconds
            )
        except subprocess.TimeoutExpired as error:
            stdout = decode_process_output(error.stdout)
            stderr = decode_process_output(error.stderr)
            return _failed_execution(
                "timed_out", target_file, started_at, started,
                error="Tirion remediation exceeded the bounded process timeout.",
                session_id=extract_session_banner(stderr),
                stdout=stdout, stderr=stderr,
            )
        except FileNotFoundError:
            return _failed_execution(
                "unavailable", target_file, started_at, started,
                error="Tirion CLI executable was not found.",
            )
    finally:
        try:
            os.unlink(instructions_path)
        except OSError:
            pass
    exit_code = process.returncode
    finished_at = utc_now()
    duration_ms = round((time.monotonic() - started) * 1000)
    stdout = decode_process_output(process.stdout)
    stderr = decode_process_output(process.stderr)
    result_json = extract_result_json(stdout)
    banner_session = extract_session_banner(stderr)
    if result_json is None:
        status = "invalid_output" if exit_code == 0 else "failed"
        return _failed_execution(
            status, target_file, started_at, started,
            error="Tirion did not return valid result JSON on stdout.",
            session_id=banner_session, exit_code=exit_code,
            stdout=stdout, stderr=stderr,
        )
    outcome = result_json.get("outcome")
    outcome = outcome if isinstance(outcome, dict) else {}
    session_id = result_json.get("session_id")
    task_requests = _local_task_requests(result_json)
    final_text = result_json.get("final_text")
    final_text = final_text if isinstance(final_text, str) else ""
    tools = result_json.get("tools")
    tool_calls = tools.get("calls") if isinstance(tools, dict) else None
    status = "completed" if (
        type(result_json.get("schema_version")) is int
        and result_json.get("schema_version") == 1
        and exit_code == 0
        and outcome.get("status") == "completed"
        and task_requests is not None
        and isinstance(session_id, str) and session_id
        and (not banner_session or session_id == banner_session)
    ) else "failed"
    error = None
    if status != "completed":
        error = (
            result_json.get("error")
            or "Tirion remediation lacked a completed local-model task request."
        )
    evidence = _base_evidence(
        status, target_file, started_at, finished_at, duration_ms,
        session_id=session_id, exit_code=exit_code,
        result={"task_requests": task_requests, "tool_calls": tool_calls,
                "final_text": final_text},
    )
    return {
        "status": status,
        "target_file": target_file,
        "exit_code": exit_code,
        "session_id": session_id,
        "duration_ms": duration_ms,
        "started_at": started_at,
        "finished_at": finished_at,
        "outcome": outcome,
        "final_text": final_text,
        "tool_calls": tool_calls,
        "task_requests": task_requests,
        "evidence": evidence,
        "error": error,
        "stdout": _redact_output(stdout)[-12000:],
        "stderr": _redact_output(stderr)[-12000:],
        "output": _redact_output((stdout + "\n" + stderr))[-12000:],
        "result_json": result_json,
    }
