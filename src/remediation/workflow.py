"""Bounded, fail-closed remediation of one supported deterministic finding.

The workflow never edits the original working tree. It scans a clean base
revision in a temporary detached worktree, asks Omega for one structured
decision, gives that decision to Tirion in a second isolated worktree on a
dedicated local branch, inspects the real diff, and verifies with tests and
SonarQube Cloud before accepting the single attempt.
"""

import hashlib
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from src.agents.evidence import calculate_source_manifest_digest
from src.agents.omega_agent import run_omega_review
from src.agents.tirion_agent import build_source_manifest, utc_now
from src.quality.scanner import scan_repository
from src.quality.sonarqube import (
    run_sonarqube_cloud_analysis,
    validate_sonarqube_evidence,
)
from src.remediation.decision import build_decision_task, parse_decision_output
from src.remediation.safety import (
    finding_is_resolved,
    inspect_candidate_diff,
    is_editable_target_path,
    select_supported_finding,
    source_ast_is_equivalent,
    target_function_name,
)
from src.remediation.tirion_editor import (
    build_tirion_remediation_prompt,
    run_tirion_remediation,
)


GIT_TIMEOUT_SECONDS = 30
TEST_TIMEOUT_SECONDS = 300
OMEGA_TIMEOUT_SECONDS = 360
TIRION_TIMEOUT_SECONDS = 1800
REVISION = re.compile(r"^[0-9a-f]{40,64}$")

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


class RemediationStopped(Exception):
    """Internal control flow for a fail-closed rejection at a named stage."""

    def __init__(self, stage: str, reasons: list[str] | str):
        super().__init__(stage)
        self.stage = stage
        self.reasons = [reasons] if isinstance(reasons, str) else list(reasons)


def _stop(stage: str, reasons: list[str] | str) -> None:
    raise RemediationStopped(stage, reasons)


def _decode(value: bytes | str | None) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value or ""


def _git(root: Path, args: list[str], *, timeout: int = GIT_TIMEOUT_SECONDS):
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        timeout=timeout,
        check=False,
    )


def _git_text(root: Path, args: list[str]) -> tuple[str | None, str | None]:
    try:
        result = _git(root, args)
    except (OSError, subprocess.TimeoutExpired) as error:
        return None, f"Git command failed: {type(error).__name__}."
    if result.returncode != 0:
        detail = _redact_output(_decode(result.stderr)).strip()
        return None, detail[-500:] if detail else "Git command failed."
    return _decode(result.stdout).strip(), None


def _sha256_file(path: Path) -> str | None:
    try:
        if path.is_symlink() or not path.is_file():
            return None
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _status_entries(root: Path) -> tuple[list[dict], str | None]:
    try:
        result = _git(
            root,
            ["status", "--porcelain=v1", "-z", "--untracked-files=all"],
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return [], f"Git status check failed: {type(error).__name__}."
    if result.returncode != 0:
        return [], "Git status check failed."
    raw = result.stdout
    entries = raw.decode("utf-8", errors="replace").split("\0")
    changes = []
    index = 0
    while index < len(entries):
        entry = entries[index]
        index += 1
        if not entry:
            continue
        if len(entry) < 4:
            return [], "Git status returned a malformed entry."
        status, path = entry[:2], entry[3:]
        changes.append({"status": status, "path": path})
        if "R" in status or "C" in status:
            if index < len(entries):
                changes.append({"status": status, "path": entries[index]})
                index += 1
    return changes, None


def repository_snapshot(root: Path) -> dict:
    """Record identity and working-tree state without changing anything."""
    head, head_error = _git_text(root, ["rev-parse", "HEAD"])
    branch, _ = _git_text(root, ["symbolic-ref", "--quiet", "--short", "HEAD"])
    entries, status_error = _status_entries(root)
    errors = [error for error in (head_error, status_error) if error]
    return {
        "path": str(root),
        "head": head,
        "branch": branch,
        "status_entries": entries,
        "status_sha256": hashlib.sha256(
            "\n".join(f"{item['status']} {item['path']}" for item in entries)
            .encode("utf-8")
        ).hexdigest(),
        "error": "; ".join(errors) if errors else None,
    }


def _run_command(
    command: list[str],
    root: Path,
    *,
    timeout: int = TEST_TIMEOUT_SECONDS,
    extra_env: dict | None = None,
) -> dict:
    started_at = utc_now()
    started = time.monotonic()
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(root)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    if extra_env:
        environment.update(extra_env)
    try:
        result = subprocess.run(
            command,
            cwd=str(root),
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        return {
            "status": "timed_out",
            "passed": False,
            "exit_code": None,
            "started_at": started_at,
            "finished_at": utc_now(),
            "duration_ms": round((time.monotonic() - started) * 1000),
            "command": command,
            "stdout": _redact_output(_decode(error.stdout))[-4000:],
            "stderr": _redact_output(_decode(error.stderr))[-4000:],
            "error": "Command exceeded its bounded timeout.",
        }
    except OSError as error:
        return {
            "status": "unavailable",
            "passed": False,
            "exit_code": None,
            "started_at": started_at,
            "finished_at": utc_now(),
            "duration_ms": round((time.monotonic() - started) * 1000),
            "command": command,
            "stdout": "",
            "stderr": "",
            "error": f"Command launch failed: {type(error).__name__}.",
        }
    return {
        "status": "completed" if result.returncode == 0 else "failed",
        "passed": result.returncode == 0,
        "exit_code": result.returncode,
        "started_at": started_at,
        "finished_at": utc_now(),
        "duration_ms": round((time.monotonic() - started) * 1000),
        "command": command,
        "stdout": _redact_output(result.stdout or "")[-4000:],
        "stderr": _redact_output(result.stderr or "")[-4000:],
        "error": None if result.returncode == 0 else "Command exited non-zero.",
    }


def _coverage_xml_summary(root: Path) -> dict:
    path = root / "coverage.xml"
    if path.is_symlink() or not path.is_file():
        return {"present": False, "error": "coverage.xml was not generated."}
    try:
        content = path.read_bytes()
    except OSError as error:
        return {"present": False,
                "error": f"coverage.xml could not be read: {type(error).__name__}."}
    valid = b"<coverage" in content[:4096]
    return {
        "present": valid,
        "bytes": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
        "error": None if valid else "coverage.xml lacks the expected root element.",
    }


def run_test_verification(
    root: str | Path,
    test_files: list[str],
    *,
    require_coverage: bool = False,
    timeout_seconds: int = TEST_TIMEOUT_SECONDS,
) -> dict:
    """Run existing tests inside an isolated worktree and capture evidence."""
    repository = Path(root).expanduser().resolve()
    if not test_files or any(
        not isinstance(item, str) or not item.startswith("tests/")
        or not item.endswith(".py")
        for item in test_files
    ):
        return {
            "status": "blocked", "passed": False, "exit_code": None,
            "started_at": utc_now(), "finished_at": utc_now(), "duration_ms": 0,
            "command": [], "stdout": "", "stderr": "",
            "error": "Relevant test files must be existing tests/*.py paths.",
            "coverage": {"present": False, "error": "Not generated."},
        }
    missing = [item for item in test_files if not (repository / item).is_file()]
    if missing:
        return {
            "status": "blocked", "passed": False, "exit_code": None,
            "started_at": utc_now(), "finished_at": utc_now(), "duration_ms": 0,
            "command": [], "stdout": "", "stderr": "",
            "error": "Relevant tests are missing: " + ", ".join(missing),
            "coverage": {"present": False, "error": "Not generated."},
        }
    started_at = utc_now()
    started = time.monotonic()
    if require_coverage:
        test_command = [
            sys.executable, "-B", "-m", "coverage", "run", "--source=src",
            "-m", "pytest", "-q", *test_files,
        ]
        test_result = _run_command(
            test_command, repository, timeout=timeout_seconds
        )
        coverage_result = None
        if test_result["passed"]:
            coverage_result = _run_command(
                [sys.executable, "-B", "-m", "coverage", "xml",
                 "-o", "coverage.xml"],
                repository,
                timeout=60,
            )
        coverage = _coverage_xml_summary(repository)
        passed = (
            test_result["passed"]
            and coverage_result is not None
            and coverage_result["passed"]
            and coverage["present"]
        )
        error = test_result["error"]
        if passed is False and error is None:
            error = (
                (coverage_result or {}).get("error")
                or coverage.get("error")
                or "Coverage verification failed."
            )
        return {
            "status": "completed" if passed else "failed",
            "passed": passed,
            "exit_code": test_result["exit_code"],
            "started_at": started_at,
            "finished_at": utc_now(),
            "duration_ms": round((time.monotonic() - started) * 1000),
            "command": test_command,
            "stdout": test_result["stdout"],
            "stderr": test_result["stderr"],
            "coverage_command": coverage_result,
            "coverage": coverage,
            "error": error,
        }
    command = [sys.executable, "-B", "-m", "pytest", "-q", *test_files]
    result = _run_command(command, repository, timeout=timeout_seconds)
    result["coverage"] = {"present": False, "error": "Not requested."}
    return result


def relevant_test_files(root: str | Path, target_file: str) -> list[str]:
    """Resolve existing test module(s) associated with the target source file."""
    repository = Path(root).expanduser().resolve()
    if not isinstance(target_file, str) or not target_file.endswith(".py"):
        return []
    stem = Path(target_file).stem
    candidates = [
        f"tests/test_{stem}.py",
        f"tests/test_{stem.replace('-', '_')}.py",
    ]
    found = []
    for candidate in candidates:
        if candidate not in found and (repository / candidate).is_file():
            found.append(candidate)
    return found


def all_test_files(root: str | Path) -> list[str]:
    """List existing test modules for a full-suite coverage verification run."""
    repository = Path(root).expanduser().resolve()
    tests_root = repository / "tests"
    if tests_root.is_symlink() or not tests_root.is_dir():
        return []
    files = []
    for path in tests_root.rglob("test_*.py"):
        if path.is_symlink() or not path.is_file():
            continue
        files.append(path.relative_to(repository).as_posix())
    return sorted(files)


def _issue_signatures(issues: list[dict], target_file: str) -> Counter:
    return Counter(
        (
            issue.get("rule_id"),
            issue.get("type"),
            issue.get("severity"),
            issue.get("message"),
        )
        for issue in issues
        if isinstance(issue, dict) and issue.get("file") == target_file
    )


def _commit_candidate(
    candidate_root: Path,
    target_file: str,
    finding: dict,
    base_revision: str,
    branch: str,
) -> tuple[str | None, dict]:
    details = {"branch": branch, "base_revision": base_revision,
               "errors": [], "commands": []}
    current_branch, branch_error = _git_text(
        candidate_root, ["symbolic-ref", "--quiet", "--short", "HEAD"]
    )
    if branch_error or current_branch != branch:
        details["errors"].append(
            "Candidate worktree is not on the dedicated remediation branch."
        )
        return None, details
    staged, add_error = _git_text(
        candidate_root, ["add", "--", target_file]
    )
    if add_error:
        details["errors"].append(f"Staging target file failed: {add_error}")
        return None, details
    changed, changed_error = _git_text(
        candidate_root, ["diff", "--cached", "--name-only"]
    )
    if changed_error:
        details["errors"].append(f"Staged diff check failed: {changed_error}")
        return None, details
    changed_paths = [line for line in (changed or "").splitlines() if line]
    details["staged_paths"] = changed_paths
    if changed_paths != [target_file]:
        details["errors"].append(
            "Staged changes must be exactly the selected target file."
        )
        return None, details
    command = [
        "git", "-C", str(candidate_root),
        "-c", "user.name=NightOwl Remediation",
        "-c", "user.email=nightowl-remediation@localhost",
        "-c", "commit.gpgsign=false",
        "commit", "--no-verify", "-q", "-m",
        f"chore(remediation): address {finding['rule_id']} in {target_file}",
    ]
    environment = os.environ.copy()
    environment["GIT_AUTHOR_NAME"] = "NightOwl Remediation"
    environment["GIT_AUTHOR_EMAIL"] = "nightowl-remediation@localhost"
    environment["GIT_COMMITTER_NAME"] = "NightOwl Remediation"
    environment["GIT_COMMITTER_EMAIL"] = "nightowl-remediation@localhost"
    try:
        result = subprocess.run(
            command, cwd=str(candidate_root), env=environment,
            capture_output=True, timeout=GIT_TIMEOUT_SECONDS, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        details["errors"].append(
            f"Candidate commit failed: {type(error).__name__}."
        )
        return None, details
    details["commands"].append({
        "argv": command, "exit_code": result.returncode,
        "stderr": _redact_output(_decode(result.stderr)).strip()[-1000:],
    })
    if result.returncode != 0:
        details["errors"].append("Candidate commit failed.")
        return None, details
    candidate_revision, revision_error = _git_text(
        candidate_root, ["rev-parse", "HEAD"]
    )
    if revision_error or not candidate_revision or not REVISION.fullmatch(candidate_revision):
        details["errors"].append("Candidate commit revision could not be verified.")
        return None, details
    parent, parent_error = _git_text(candidate_root, ["rev-parse", "HEAD^"])
    if parent_error or parent != base_revision:
        details["errors"].append(
            "Candidate commit parent does not match the base revision."
        )
        return None, details
    diff_names, diff_error = _git_text(
        candidate_root,
        ["diff", "--name-only", base_revision, candidate_revision],
    )
    if diff_error or [line for line in (diff_names or "").splitlines()
                      if line] != [target_file]:
        details["errors"].append(
            "Committed candidate diff does not touch exactly the target file."
        )
        return None, details
    clean, clean_error = _git_text(
        candidate_root,
        ["status", "--porcelain", "--", "src", "tests",
         ".sonarcloud.properties", ".gitignore"],
    )
    if clean_error or (clean or "").strip():
        details["errors"].append(
            "Candidate analysis inputs are not clean after commit."
        )
        return None, details
    details["revision"] = candidate_revision
    return candidate_revision, details


def _create_worktrees(root: Path, base_revision: str, run_id: str) -> dict:
    temp_root = Path(tempfile.mkdtemp(prefix="nightowl-remediation-"))
    baseline = temp_root / "baseline"
    candidate = temp_root / "candidate"
    branch = f"nightowl-remediation/{run_id}"
    details = {
        "temp_root": str(temp_root),
        "baseline_worktree": str(baseline),
        "candidate_worktree": str(candidate),
        "branch": branch,
        "errors": [],
    }
    check, check_error = _git_text(
        root, ["check-ref-format", "--branch", branch]
    )
    if check_error or not check:
        details["errors"].append("Dedicated remediation branch name is invalid.")
        return details
    try:
        baseline_result = _git(
            root, ["worktree", "add", "--detach", str(baseline), base_revision]
        )
        if baseline_result.returncode != 0:
            details["errors"].append(
                "Could not create isolated baseline worktree: "
                + _redact_output(_decode(baseline_result.stderr)).strip()[-500:]
            )
            return details
        candidate_result = _git(
            root,
            ["worktree", "add", "-b", branch, str(candidate), base_revision],
        )
        if candidate_result.returncode != 0:
            details["errors"].append(
                "Could not create isolated candidate worktree: "
                + _redact_output(_decode(candidate_result.stderr)).strip()[-500:]
            )
            return details
    except (OSError, subprocess.TimeoutExpired) as error:
        details["errors"].append(
            f"Worktree creation failed: {type(error).__name__}."
        )
    return details


def _cleanup_worktrees(
    root: Path,
    worktrees: dict,
    *,
    committed: bool,
) -> dict:
    cleanup = {
        "worktrees_removed": [],
        "branch_deleted": False,
        "branch_preserved": False,
        "errors": [],
    }
    temp_root = worktrees.get("temp_root")
    branch = worktrees.get("branch")
    for key in ("baseline_worktree", "candidate_worktree"):
        path = worktrees.get(key)
        if not path or not Path(path).exists():
            continue
        try:
            result = _git(root, ["worktree", "remove", "--force", path])
            if result.returncode == 0:
                cleanup["worktrees_removed"].append(key)
            else:
                cleanup["errors"].append(
                    f"Could not remove {key}: "
                    + _redact_output(_decode(result.stderr)).strip()[-300:]
                )
        except (OSError, subprocess.TimeoutExpired) as error:
            cleanup["errors"].append(
                f"Could not remove {key}: {type(error).__name__}."
            )
    try:
        _git(root, ["worktree", "prune"])
    except (OSError, subprocess.TimeoutExpired):
        pass
    if temp_root:
        try:
            shutil.rmtree(temp_root, ignore_errors=True)
        except OSError:
            cleanup["errors"].append("Temporary remediation directory was not removed.")
    if branch:
        exists, _ = _git_text(
            root, ["rev-parse", "--verify", f"refs/heads/{branch}"]
        )
        if exists:
            if committed:
                cleanup["branch_preserved"] = True
            else:
                try:
                    deleted = _git(root, ["branch", "-D", branch])
                    if deleted.returncode == 0:
                        cleanup["branch_deleted"] = True
                    else:
                        cleanup["errors"].append(
                            "Could not delete unused remediation branch."
                        )
                except (OSError, subprocess.TimeoutExpired) as error:
                    cleanup["errors"].append(
                        f"Could not delete unused branch: {type(error).__name__}."
                    )
    return cleanup


def _summarize_tirion_result(result: dict) -> dict:
    result = result if isinstance(result, dict) else {}
    result_json = result.get("result_json")
    result_json = result_json if isinstance(result_json, dict) else {}
    return {
        "status": result.get("status"),
        "exit_code": result.get("exit_code"),
        "session_id": result.get("session_id"),
        "duration_ms": result.get("duration_ms"),
        "started_at": result.get("started_at"),
        "finished_at": result.get("finished_at"),
        "outcome": result.get("outcome"),
        "final_text": result.get("final_text", ""),
        "tool_calls": result.get("tool_calls"),
        "task_requests": result.get("task_requests"),
        "error": result.get("error"),
        "tools": result_json.get("tools"),
        "permissions": result_json.get("permissions"),
        "usage": result_json.get("usage"),
        "stderr": (result.get("stderr") or "")[-4000:],
    }


def _summarize_omega_result(result: dict, parsed: dict, *, started_at, finished_at) -> dict:
    result = result if isinstance(result, dict) else {}
    return {
        "status": result.get("status"),
        "exit_code": result.get("exit_code"),
        "session_id": result.get("session_id"),
        "duration_ms": result.get("duration_ms"),
        "started_at": started_at,
        "finished_at": finished_at,
        "structured": parsed.get("structured", False),
        "decision": parsed.get("decision"),
        "parse_error": parsed.get("error"),
        "error": (
            None if result.get("status") == "completed"
            else result.get("output", "")[-1000:]
        ),
        "raw_output": result.get("output", "")[-12000:],
    }


def _summarize_sonar(result: dict, validation_error: str | None) -> dict:
    result = result if isinstance(result, dict) else {}
    gate_line = ""
    for line in str(result.get("output", "")).splitlines():
        if "QUALITY GATE STATUS:" in line:
            gate_line = line.strip()
    return {
        "status": result.get("status"),
        "valid": validation_error is None,
        "validation_error": validation_error,
        "project_key": result.get("project_key"),
        "revision": result.get("revision"),
        "exit_code": result.get("exit_code"),
        "quality_gate_status": result.get("quality_gate_status"),
        "quality_gate_line": gate_line,
        "started_at": result.get("started_at"),
        "finished_at": result.get("finished_at"),
        "duration_ms": result.get("duration_ms"),
        "work_directory": result.get("work_directory"),
        "output": result.get("output", ""),
    }


def run_bounded_remediation(
    repository_path: str,
    rule_id: str = "NW001",
    *,
    omega_timeout_seconds: int = OMEGA_TIMEOUT_SECONDS,
    tirion_timeout_seconds: int = TIRION_TIMEOUT_SECONDS,
    test_timeout_seconds: int = TEST_TIMEOUT_SECONDS,
) -> dict:
    """Attempt at most one bounded remediation and return durable evidence."""
    started_at = utc_now()
    started = time.monotonic()
    root = Path(repository_path).expanduser().resolve()
    evidence = {
        "schema_version": 1,
        "workflow": "nightowl-bounded-remediation",
        "run_id": None,
        "status": "rejected",
        "accepted": False,
        "rejected_stage": None,
        "rejection_reasons": [],
        "started_at": started_at,
        "finished_at": None,
        "duration_ms": None,
        "limits": {
            "max_findings_per_attempt": 1,
            "max_repair_attempts": 1,
            "retries": 0,
            "automatic_push": False,
            "original_working_tree_edits": 0,
            "git_history_rewrite": False,
        },
        "repository": {"path": str(root)},
        "finding_source": None,
        "finding": None,
        "source_context": None,
        "baseline_scan": None,
        "omega": None,
        "tirion": None,
        "diff": None,
        "commit": None,
        "resolution": None,
        "tests": {"baseline": None, "candidate_relevant": None,
                  "candidate_suite": None},
        "sonarqube": {"before": None, "after": None,
                      "quality_gate_not_regressed": False},
        "original_working_tree_untouched": False,
        "cleanup": None,
    }
    worktrees = {}
    committed = False
    original_before = None
    original_target_before = None
    current_stage = "preflight"
    try:
        if not root.is_dir():
            _stop("preflight", "Repository directory does not exist.")
        toplevel, top_error = _git_text(root, ["rev-parse", "--show-toplevel"])
        if top_error or not toplevel:
            _stop("preflight", top_error or "Selected directory is not a Git repository.")
        root = Path(toplevel).resolve()
        evidence["repository"]["path"] = str(root)
        base_revision, revision_error = _git_text(root, ["rev-parse", "HEAD"])
        if revision_error or not base_revision or not REVISION.fullmatch(base_revision):
            _stop("preflight", revision_error or "Base Git revision is unavailable.")
        original_before = repository_snapshot(root)
        if original_before["error"]:
            _stop("preflight", original_before["error"])
        evidence["repository"].update({
            "base_revision": base_revision,
            "base_branch": original_before["branch"],
            "original_snapshot_before": original_before,
        })
        run_id = (
            datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            + "-" + secrets.token_hex(4)
        )
        evidence["run_id"] = run_id
        worktrees = _create_worktrees(root, base_revision, run_id)
        evidence["repository"]["worktrees"] = worktrees
        if worktrees["errors"]:
            _stop("isolated_worktree", worktrees["errors"])
        baseline_root = Path(worktrees["baseline_worktree"])
        candidate_root = Path(worktrees["candidate_worktree"])
        branch = worktrees["branch"]

        current_stage = "repository_scan"
        baseline_scan = scan_repository(str(baseline_root))
        evidence["baseline_scan"] = {
            "repository_path": str(baseline_root),
            "revision": base_revision,
            "total_files": baseline_scan.get("total_files"),
            "issue_count": len(baseline_scan.get("quality_issues", [])),
            "issues": baseline_scan.get("quality_issues", []),
        }
        try:
            finding = select_supported_finding(baseline_scan, rule_id)
        except ValueError as error:
            _stop("finding_selection", str(error))
        if finding is None:
            _stop(
                "finding_selection",
                f"No supported {rule_id} finding exists in editable src/ files.",
            )
        evidence["finding"] = finding
        evidence["finding_source"] = finding["source"]
        target_file = finding["file"]
        original_target_before = _sha256_file(root.joinpath(*target_file.split("/")))

        current_stage = "source_context"
        try:
            source_manifest = build_source_manifest(str(baseline_root), [target_file])
        except (ValueError, OSError) as error:
            _stop("source_context", f"Verified source context failed: {error}")
        manifest_digest = calculate_source_manifest_digest(source_manifest)
        evidence["source_context"] = {
            "transport": "inline_stdin",
            "manifest_sha256": manifest_digest,
            "files": [{
                "path": item["path"],
                "sha256": item["sha256"],
                "bytes": len(item["content"].encode("utf-8")),
            } for item in source_manifest],
        }
        baseline_source = source_manifest[0]["content"]
        function_name = target_function_name(finding)
        if function_name is None or function_name not in baseline_source:
            _stop("source_context", "Reported function name is not present in source.")
        resolved_before = finding_is_resolved(
            finding, baseline_source, baseline_scan["quality_issues"]
        )
        if resolved_before.get("resolved") is not False:
            _stop("source_context", "Selected finding is not reproducible at base revision.")
        test_files = relevant_test_files(baseline_root, target_file)
        if not test_files:
            _stop(
                "verification_unavailable",
                "No relevant existing test module was found for the target file.",
            )
        evidence["repository"]["relevant_tests"] = test_files
        full_test_files = all_test_files(baseline_root)
        if not full_test_files:
            _stop(
                "verification_unavailable",
                "No existing test modules were found for full-suite verification.",
            )
        evidence["repository"]["full_test_files"] = full_test_files
        original_after_selection = repository_snapshot(root)
        if not original_target_before:
            _stop("preflight", "Original target file digest could not be captured.")
        if original_after_selection["error"]:
            _stop("preflight", original_after_selection["error"])

        # Baseline verification must exist before any model repair attempt.
        current_stage = "baseline_tests"
        baseline_tests = run_test_verification(
            baseline_root, full_test_files, require_coverage=True,
            timeout_seconds=test_timeout_seconds,
        )
        evidence["tests"]["baseline"] = baseline_tests
        if not baseline_tests.get("passed"):
            _stop(
                "baseline_tests",
                baseline_tests.get("error") or "Baseline test verification failed.",
            )

        current_stage = "sonarqube_before"
        sonar_before = run_sonarqube_cloud_analysis(
            str(baseline_root), expected_revision=base_revision
        )
        sonar_before_evidence, sonar_before_error = validate_sonarqube_evidence(
            sonar_before
        )
        evidence["sonarqube"]["before"] = _summarize_sonar(
            sonar_before, sonar_before_error
        )
        if sonar_before_evidence is None:
            _stop(
                "sonarqube_before",
                sonar_before_error or "Baseline SonarQube verification failed.",
            )
        if sonar_before_evidence["revision"] != base_revision:
            _stop("sonarqube_before", "Baseline SonarQube revision does not match base revision.")

        # Exactly one structured Omega decision for the single selected finding.
        current_stage = "omega_decision"
        omega_started_at = utc_now()
        try:
            omega_result = run_omega_review(
                task=build_decision_task(finding, source_manifest),
                workspace=str(baseline_root),
                timeout_seconds=omega_timeout_seconds,
            )
        except Exception as error:
            omega_result = {"status": "failed", "output": "",
                            "error": f"{type(error).__name__}: {error}"}
        omega_finished_at = utc_now()
        parsed_decision = parse_decision_output(
            omega_result.get("output", ""), finding
        )
        evidence["omega"] = _summarize_omega_result(
            omega_result, parsed_decision,
            started_at=omega_started_at, finished_at=omega_finished_at,
        )
        if omega_result.get("status") != "completed" or omega_result.get("exit_code") != 0:
            _stop(
                "omega_decision",
                omega_result.get("error")
                or f"Omega execution status was {omega_result.get('status')!r}.",
            )
        if not parsed_decision["structured"]:
            _stop(
                "omega_decision",
                parsed_decision["error"] or "Omega did not return a valid decision.",
            )
        decision = parsed_decision["decision"]
        if decision["applicable"] is not True:
            _stop("omega_decision", "Omega judged the finding not applicable for remediation.")
        if not is_editable_target_path(decision["target_file"]):
            _stop("omega_decision", "Omega decision target is not an editable src/ file.")

        # Exactly one Tirion edit attempt in the isolated candidate worktree.
        current_stage = "tirion_edit"
        target_path = candidate_root.joinpath(*target_file.split("/"))
        before_sha256 = _sha256_file(target_path)
        if not before_sha256:
            _stop("tirion_edit", "Candidate target file is missing before edit.")
        tirion_prompt = build_tirion_remediation_prompt(
            finding, decision, source_manifest
        )
        try:
            tirion_result = run_tirion_remediation(
                task=tirion_prompt,
                workspace=str(candidate_root),
                target_file=target_file,
                timeout_seconds=tirion_timeout_seconds,
            )
        except Exception as error:
            tirion_result = {
                "status": "failed", "error": f"{type(error).__name__}: {error}",
                "target_file": target_file,
            }
        evidence["tirion"] = _summarize_tirion_result(tirion_result)

        current_stage = "diff_safety"
        try:
            diff_inspection = inspect_candidate_diff(
                candidate_root, target_file, before_sha256
            )
        except Exception as error:
            diff_inspection = {
                "safe": False, "errors": [
                    f"Diff inspection raised {type(error).__name__}: {error}"
                ], "changed_paths": [], "status_entries": [], "diff": "",
            }
        evidence["diff"] = diff_inspection
        if tirion_result.get("status") != "completed":
            _stop(
                "tirion_edit",
                tirion_result.get("error")
                or f"Tirion remediation status was {tirion_result.get('status')!r}.",
            )
        if not diff_inspection.get("safe"):
            _stop(
                "diff_safety",
                diff_inspection.get("errors") or "Candidate diff failed safety checks.",
            )
        try:
            candidate_source_after = target_path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            candidate_source_after = ""
            evidence["diff"]["safe"] = False
            evidence["diff"]["errors"].append(
                f"Candidate source could not be read for semantic diff check: "
                f"{type(error).__name__}."
            )
        semantics_preserved = source_ast_is_equivalent(
            baseline_source, candidate_source_after
        )
        evidence["diff"]["ast_semantics_preserved"] = semantics_preserved
        if not semantics_preserved:
            _stop(
                "diff_safety",
                "Candidate diff changed Python AST semantics; only a minimal "
                "behavior-preserving edit is accepted.",
            )

        current_stage = "candidate_commit"
        candidate_revision, commit_details = _commit_candidate(
            candidate_root, target_file, finding, base_revision, branch
        )
        evidence["commit"] = commit_details
        if commit_details["errors"] or candidate_revision is None:
            _stop(
                "candidate_commit",
                commit_details["errors"] or "Candidate commit failed.",
            )
        committed = True
        committed_diff, diff_error = _git_text(
            candidate_root,
            ["diff", "--no-ext-diff", "--no-color", "--unified=3",
             base_revision, candidate_revision, "--", target_file],
        )
        if diff_error:
            _stop("candidate_commit", "Committed candidate diff could not be captured.")
        evidence["diff"]["committed_diff"] = committed_diff

        current_stage = "finding_resolution"
        candidate_scan = scan_repository(str(candidate_root))
        after_source_path = candidate_root.joinpath(*target_file.split("/"))
        try:
            after_source = after_source_path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            _stop("finding_resolution", f"Candidate source could not be read: {type(error).__name__}.")
        resolution = finding_is_resolved(
            finding, after_source, candidate_scan.get("quality_issues", [])
        )
        before_signatures = _issue_signatures(
            baseline_scan.get("quality_issues", []), target_file
        )
        after_signatures = _issue_signatures(
            candidate_scan.get("quality_issues", []), target_file
        )
        new_issues = list((after_signatures - before_signatures).elements())
        resolution["target_file_issues_before"] = sum(before_signatures.values())
        resolution["target_file_issues_after"] = sum(after_signatures.values())
        resolution["new_target_file_issues"] = [
            {"rule_id": item[0], "type": item[1], "severity": item[2],
             "message": item[3]}
            for item in new_issues
        ]
        evidence["resolution"] = resolution
        if not resolution.get("resolved"):
            _stop(
                "finding_resolution",
                resolution.get("error") or "Selected finding was not resolved.",
            )
        if new_issues:
            _stop(
                "finding_resolution",
                "Candidate introduced new deterministic issues in the target file.",
            )

        current_stage = "candidate_tests"
        relevant_tests = run_test_verification(
            candidate_root, test_files, require_coverage=False,
            timeout_seconds=test_timeout_seconds,
        )
        evidence["tests"]["candidate_relevant"] = relevant_tests
        if not relevant_tests.get("passed"):
            _stop(
                "relevant_tests",
                relevant_tests.get("error") or "Relevant tests failed or were unavailable.",
            )
        candidate_suite = run_test_verification(
            candidate_root, full_test_files, require_coverage=True,
            timeout_seconds=test_timeout_seconds,
        )
        evidence["tests"]["candidate_suite"] = candidate_suite
        if not candidate_suite.get("passed"):
            _stop(
                "candidate_tests",
                candidate_suite.get("error") or "Candidate test suite failed.",
            )

        current_stage = "sonarqube_after"
        sonar_after = run_sonarqube_cloud_analysis(
            str(candidate_root), expected_revision=candidate_revision
        )
        sonar_after_evidence, sonar_after_error = validate_sonarqube_evidence(
            sonar_after
        )
        evidence["sonarqube"]["after"] = _summarize_sonar(
            sonar_after, sonar_after_error
        )
        if sonar_after_evidence is None:
            _stop(
                "sonarqube_after",
                sonar_after_error or "Candidate SonarQube verification failed.",
            )
        if sonar_after_evidence["revision"] != candidate_revision:
            _stop(
                "sonarqube_after",
                "Candidate SonarQube revision does not match candidate revision.",
            )
        not_regressed = (
            sonar_before_evidence["quality_gate_status"] == "PASSED"
            and sonar_after_evidence["quality_gate_status"] == "PASSED"
        )
        evidence["sonarqube"]["quality_gate_not_regressed"] = not_regressed
        if not not_regressed:
            _stop("sonarqube_after", "SonarQube quality gate regressed.")

        evidence["status"] = "accepted"
        evidence["accepted"] = True
        evidence["rejected_stage"] = None
        evidence["rejection_reasons"] = []
    except RemediationStopped as stopped:
        evidence["status"] = "rejected"
        evidence["accepted"] = False
        evidence["rejected_stage"] = stopped.stage
        evidence["rejection_reasons"] = stopped.reasons
    except Exception as error:  # Fail closed on any unexpected integration error.
        evidence["status"] = "rejected"
        evidence["accepted"] = False
        evidence["rejected_stage"] = current_stage
        evidence["rejection_reasons"] = [
            f"Unexpected {type(error).__name__} during {current_stage}: {error}"
        ]
    finally:
        try:
            evidence["cleanup"] = _cleanup_worktrees(
                root, worktrees, committed=committed
            )
        except Exception as error:
            evidence["cleanup"] = {
                "errors": [f"Cleanup raised {type(error).__name__}: {error}"]
            }
        original_after = repository_snapshot(root) if root.is_dir() else None
        if original_after is not None:
            evidence["repository"]["original_snapshot_after"] = original_after
            target_file = (evidence.get("finding") or {}).get("file")
            original_target_after = (
                _sha256_file(root.joinpath(*target_file.split("/")))
                if target_file else None
            )
            untouched = (
                original_before is not None
                and original_after.get("error") is None
                and original_before["head"] == original_after["head"]
                and original_before["branch"] == original_after["branch"]
                and original_before["status_entries"] == original_after["status_entries"]
                and original_target_before == original_target_after
            )
            evidence["original_working_tree_untouched"] = untouched
            if not untouched and evidence["status"] == "accepted":
                evidence["status"] = "rejected"
                evidence["accepted"] = False
                evidence["rejected_stage"] = "original_tree_integrity"
                evidence["rejection_reasons"] = [
                    "Original working tree or base revision changed during remediation."
                ]
        finished_at = utc_now()
        evidence["finished_at"] = finished_at
        evidence["duration_ms"] = round((time.monotonic() - started) * 1000)
    return evidence
