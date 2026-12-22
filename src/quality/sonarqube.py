"""Bounded SonarQube Cloud analysis and quality-gate evidence."""

import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path


GATE_PASS = re.compile(r"QUALITY GATE STATUS:\s*PASSED\b", re.IGNORECASE)
REVISION = re.compile(r"^[0-9a-f]{40,64}$")
QUALITY_GATE_TIMEOUT_SECONDS = 600
PROCESS_TIMEOUT_SECONDS = 660
SHELL_META = re.compile(r'[&|<>^%!()"\r\n]')
SAFE_SONAR_ID = re.compile(r"^[A-Za-z0-9_.:-]+$")
ANALYSIS_INPUT_PATHS = ("src", "tests", ".sonarcloud.properties", ".gitignore")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _decode_output(value: str | bytes | None) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value or ""


def validate_sonarqube_evidence(value: object):
    """Accept only a zero-exit scanner run with an explicit passed gate."""
    fields = {
        "status", "project_key", "revision", "exit_code", "quality_gate_status",
        "started_at", "finished_at", "duration_ms", "work_directory", "output",
    }
    if not isinstance(value, dict):
        return None, "SonarQube evidence must be an object."
    if set(value) != fields:
        missing = fields - value.keys()
        extra = value.keys() - fields
        if missing:
            return None, f"SonarQube evidence is missing fields: {', '.join(sorted(missing))}"
        return None, f"SonarQube evidence has unsupported fields: {', '.join(sorted(extra))}"
    if value["status"] != "completed":
        return None, "SonarQube analysis status must be completed."
    if not isinstance(value["project_key"], str) or not value["project_key"].strip():
        return None, "SonarQube project_key must be a nonempty string."
    if not isinstance(value["revision"], str) or REVISION.fullmatch(value["revision"]) is None:
        return None, "SonarQube revision must be a lowercase Git object ID."
    if type(value["exit_code"]) is not int or value["exit_code"] != 0:
        return None, "SonarQube scanner exit_code must be integer zero."
    if value["quality_gate_status"] != "PASSED":
        return None, "SonarQube quality_gate_status must be PASSED."
    if not isinstance(value["output"], str) or not GATE_PASS.search(value["output"]):
        return None, "SonarQube output lacks an explicit passed quality-gate result."
    if type(value["duration_ms"]) is not int or value["duration_ms"] < 0:
        return None, "SonarQube duration_ms must be a nonnegative integer."
    for field in ("started_at", "finished_at"):
        if not isinstance(value[field], str) or not value[field].strip():
            return None, f"SonarQube {field} must be a nonempty timestamp."
        try:
            parsed = datetime.fromisoformat(value[field].replace("Z", "+00:00"))
        except ValueError:
            return None, f"SonarQube {field} must be an ISO timestamp."
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None, f"SonarQube {field} must include a timezone."
    if not isinstance(value["work_directory"], str) or not value["work_directory"].strip():
        return None, "SonarQube work_directory must identify the preserved scanner artifacts."
    return dict(value), None


def _failed(status, started_at, start, *, revision=None, project_key=None,
            exit_code=None, output="", work_directory="", quality_gate_status="UNKNOWN"):
    return {
        "status": status,
        "project_key": project_key or "",
        "revision": revision or "",
        "exit_code": exit_code,
        "quality_gate_status": quality_gate_status,
        "started_at": started_at,
        "finished_at": utc_now(),
        "duration_ms": round((time.monotonic() - start) * 1000),
        "work_directory": work_directory,
        "output": output[-12000:],
    }


def _git_revision(root: Path) -> tuple[str | None, str | None]:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True,
            text=True, timeout=5, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return None, f"Git revision check failed: {type(error).__name__}."
    revision = result.stdout.strip()
    if result.returncode != 0 or REVISION.fullmatch(revision) is None:
        return None, "Could not identify the current Git revision."
    return revision, None


def _analysis_inputs_clean(root: Path) -> tuple[bool, str | None]:
    if not (root / ".gitignore").is_file():
        return False, "Root .gitignore is missing."
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain", "--", *ANALYSIS_INPUT_PATHS],
            capture_output=True, text=True, timeout=5, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return False, f"Git cleanliness check failed: {type(error).__name__}."
    if result.returncode != 0:
        return False, "Could not verify that SonarQube analysis inputs are clean."
    if result.stdout.strip():
        return False, "Tracked or untracked analysis inputs are modified."
    return True, None


def _normalize_scanner_path(scanner: str) -> str:
    """Remove a matched pair of surrounding quotes from a Windows path."""
    normalized = scanner.strip()
    if len(normalized) >= 2 and normalized[0] == normalized[-1] == '"':
        normalized = normalized[1:-1]
    return normalized


def _scanner_command(scanner: str, args: list[str], *, windows: bool | None = None) -> list[str]:
    """Build safe native or batch invocation; reject shell syntax before cmd.exe."""
    if not isinstance(scanner, str) or not scanner.strip():
        raise ValueError("SONAR_SCANNER must be one executable path without shell syntax.")
    scanner = _normalize_scanner_path(scanner)
    if not scanner or SHELL_META.search(scanner):
        raise ValueError("SONAR_SCANNER must be one executable path without shell syntax.")
    if any(not isinstance(arg, str) or SHELL_META.search(arg) for arg in args):
        raise ValueError("SonarScanner arguments contain shell metacharacters.")
    windows = os.name == "nt" if windows is None else windows
    if windows and scanner.lower().endswith((".cmd", ".bat")):
        return ["cmd.exe", "/d", "/c", "call", scanner, *args]
    return [scanner, *args]


def _resolve_scanner() -> str | None:
    """Resolve a scanner executable path without accepting embedded arguments."""
    configured = os.environ.get("SONAR_SCANNER")
    if configured:
        normalized = _normalize_scanner_path(configured)
        if not normalized or SHELL_META.search(normalized):
            return None
        candidate = shutil.which(normalized) or normalized
        if Path(candidate).is_file():
            return str(Path(candidate).resolve())
        return None
    discovered = shutil.which("sonar-scanner")
    return str(Path(discovered).resolve()) if discovered else None


def sonarqube_preflight(repository: str, expected_revision: str | None = None) -> dict:
    """Check local configuration and exact revision before invoking agents."""
    root = Path(repository).expanduser().resolve()
    token = os.environ.get("SONAR_TOKEN", "")
    organization = os.environ.get("SONAR_ORGANIZATION", "")
    project_key = os.environ.get("SONAR_PROJECT_KEY", "")
    if not token or not organization or not project_key:
        return {"ready": False, "status": "blocked",
                "error": "SONAR_TOKEN, SONAR_ORGANIZATION, and SONAR_PROJECT_KEY are required."}
    if not root.is_dir() or not (root / ".sonarcloud.properties").is_file():
        return {"ready": False, "status": "blocked",
                "error": "Repository or .sonarcloud.properties is unavailable."}
    revision, revision_error = _git_revision(root)
    if revision_error:
        return {"ready": False, "status": "blocked", "error": revision_error}
    if expected_revision is not None and revision != expected_revision:
        return {"ready": False, "status": "blocked", "revision": revision,
                "error": "Git HEAD changed from the workflow's intended revision."}
    clean, clean_error = _analysis_inputs_clean(root)
    if not clean:
        return {"ready": False, "status": "blocked", "revision": revision,
                "error": clean_error or "Analysis inputs are modified."}
    if not isinstance(organization, str) or SAFE_SONAR_ID.fullmatch(organization) is None:
        return {"ready": False, "status": "blocked", "revision": revision,
                "error": "SONAR_ORGANIZATION contains unsupported characters."}
    if not isinstance(project_key, str) or SAFE_SONAR_ID.fullmatch(project_key) is None:
        return {"ready": False, "status": "blocked", "revision": revision,
                "error": "SONAR_PROJECT_KEY contains unsupported characters."}
    scanner = _resolve_scanner()
    if not scanner:
        return {"ready": False, "status": "unavailable",
                "error": "SonarScanner CLI was not found."}
    return {"ready": True, "status": "ready", "revision": revision,
            "project_key": project_key}


def run_sonarqube_cloud_analysis(repository: str, expected_revision: str | None = None) -> dict:
    """Run the configured scanner and require its explicit Cloud gate result."""
    started_at = utc_now()
    start = time.monotonic()
    root = Path(repository).expanduser().resolve()
    preflight = sonarqube_preflight(str(root), expected_revision=expected_revision)
    if not preflight["ready"]:
        return _failed(preflight["status"], started_at, start,
                       revision=preflight.get("revision"),
                       project_key=os.environ.get("SONAR_PROJECT_KEY"),
                       output=preflight["error"])
    token = os.environ["SONAR_TOKEN"]
    organization = os.environ["SONAR_ORGANIZATION"]
    project_key = preflight["project_key"]
    revision = preflight["revision"]
    expected_revision = expected_revision or revision
    if revision != expected_revision:
        return _failed("revision_mismatch", started_at, start, revision=revision,
                       project_key=project_key,
                       output="Git HEAD does not match the expected workflow revision.")
    scanner = _resolve_scanner()
    config = root / ".sonarcloud.properties"

    work_directory = tempfile.mkdtemp(prefix="nightowl-sonar-")
    args = [
        "-Dproject.settings=" + str(config),
        "-Dsonar.organization=" + organization,
        "-Dsonar.projectKey=" + project_key,
        "-Dsonar.qualitygate.wait=true",
        f"-Dsonar.qualitygate.timeout={QUALITY_GATE_TIMEOUT_SECONDS}",
        "-Dsonar.working.directory=" + work_directory,
    ]
    try:
        command = _scanner_command(scanner, args)
    except ValueError as error:
        return _failed("blocked", started_at, start, revision=revision,
                       project_key=project_key, output=str(error),
                       work_directory=work_directory)
    before_revision, revision_error = _git_revision(root)
    clean_before, clean_error = _analysis_inputs_clean(root)
    if revision_error or before_revision != expected_revision:
        return _failed("revision_mismatch", started_at, start,
                       revision=before_revision, project_key=project_key,
                       output="Git HEAD changed before SonarQube scanner launch.",
                       work_directory=work_directory)
    if not clean_before:
        return _failed("dirty_inputs", started_at, start,
                       revision=before_revision, project_key=project_key,
                       output="Analysis inputs became dirty before scanner launch: "
                       + (clean_error or "unknown cleanliness failure"),
                       work_directory=work_directory)
    environment = os.environ.copy()
    environment["SONAR_TOKEN"] = token
    try:
        result = subprocess.run(
            command, cwd=str(root), env=environment, capture_output=True,
            text=True, timeout=PROCESS_TIMEOUT_SECONDS, check=False,
        )
    except subprocess.TimeoutExpired as error:
        output = _decode_output(error.stdout) + "\n" + _decode_output(error.stderr)
        output = output.replace(token, "[REDACTED]")
        return _failed("timed_out", started_at, start, revision=revision,
                       project_key=project_key, output=output,
                       work_directory=work_directory)
    except OSError as error:
        return _failed("failed", started_at, start, revision=revision,
                       project_key=project_key,
                       output=f"SonarScanner launch failed: {type(error).__name__}.",
                       work_directory=work_directory)

    output = (result.stdout or "") + "\n" + (result.stderr or "")
    output = output.replace(token, "[REDACTED]")
    # A passing gate is not evidence for the intended run if HEAD or any
    # analysis input changed while the scanner was executing.
    after_revision, revision_error = _git_revision(root)
    clean_after, clean_error = _analysis_inputs_clean(root)
    post_output = ((result.stdout or "") + "\n" + (result.stderr or "")).replace(
        token, "[REDACTED]"
    )
    if revision_error or after_revision != expected_revision:
        return _failed("revision_mismatch", started_at, start,
                       revision=after_revision, project_key=project_key,
                       exit_code=result.returncode,
                       output=post_output + "\nGit HEAD changed during SonarQube analysis.",
                       work_directory=work_directory)
    if not clean_after:
        return _failed("dirty_inputs", started_at, start,
                       revision=after_revision, project_key=project_key,
                       exit_code=result.returncode,
                       output=post_output
                       + "\nAnalysis inputs became dirty during SonarQube analysis: "
                       + (clean_error or "unknown cleanliness failure"),
                       work_directory=work_directory)
    if result.returncode != 0:
        return _failed("failed", started_at, start, revision=revision,
                       project_key=project_key, exit_code=result.returncode,
                       output=output, work_directory=work_directory)
    if not GATE_PASS.search(output):
        return _failed("invalid_output", started_at, start, revision=revision,
                       project_key=project_key, exit_code=result.returncode,
                       output=output, work_directory=work_directory)

    evidence = {
        "status": "completed", "project_key": project_key,
        "revision": revision, "exit_code": result.returncode,
        "quality_gate_status": "PASSED", "started_at": started_at,
        "finished_at": utc_now(),
        "duration_ms": round((time.monotonic() - start) * 1000),
        "work_directory": work_directory, "output": output[-12000:],
    }
    return evidence
