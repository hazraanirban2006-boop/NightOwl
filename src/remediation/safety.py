"""Fail-closed safety checks for the bounded remediation vertical slice."""

import ast
import hashlib
import os
import re
import subprocess
from pathlib import Path

from src.agents.evidence import is_repository_relative_path


SUPPORTED_RULES = frozenset({"NW001"})
MAX_DIFF_CHARS = 20_000
PROTECTED_PREFIXES = (
    "tests/",
    ".github/",
    ".git/",
    ".omega/",
    "logs/",
    "scripts/",
    "docs/",
    "frontend/",
)
PROTECTED_NAMES = frozenset({
    ".gitignore",
    ".sonarcloud.properties",
    "coverage.xml",
    ".coverage",
    "pytest.ini",
    "requirements.txt",
    "README.md",
    "LICENSE",
})
PROTECTED_PARTS = (
    "secret",
    "credential",
    "password",
    "token",
    ".env",
)
LONG_FUNCTION = re.compile(r"Function '([^']+)' is too long \((\d+) lines\)\.")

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


def is_protected_path(path: object) -> bool:
    """Return whether a repository-relative path is protected from edits."""
    if not is_repository_relative_path(path):
        return True
    normalized = path.lower()
    if any(normalized.startswith(prefix) for prefix in PROTECTED_PREFIXES):
        return True
    if path.rsplit("/", 1)[-1] in PROTECTED_NAMES:
        return True
    if any(part in normalized for part in PROTECTED_PARTS):
        return True
    return normalized.endswith((".lock", ".pem", ".key"))


def is_editable_target_path(path: object) -> bool:
    """Allow only protected-free Python production files under src/."""
    return (
        isinstance(path, str)
        and is_repository_relative_path(path)
        and path.startswith("src/")
        and path.endswith(".py")
        and not is_protected_path(path)
    )


def _finding_length(finding: dict) -> int:
    match = LONG_FUNCTION.search(str(finding.get("message", "")))
    return int(match.group(2)) if match else 10**9


def select_supported_finding(
    scan_result: dict,
    rule_id: str = "NW001",
) -> dict | None:
    """Select exactly one reproducible supported finding deterministically."""
    if rule_id not in SUPPORTED_RULES:
        raise ValueError(f"Unsupported remediation rule: {rule_id}")
    issues = scan_result.get("quality_issues", [])
    if not isinstance(issues, list):
        return None
    candidates = [
        issue for issue in issues
        if isinstance(issue, dict)
        and issue.get("rule_id") == rule_id
        and is_editable_target_path(issue.get("file"))
        and type(issue.get("line")) is int
        and issue["line"] >= 1
        and isinstance(issue.get("severity"), str)
        and isinstance(issue.get("message"), str)
    ]
    if not candidates:
        return None
    selected = min(
        candidates,
        key=lambda item: (_finding_length(item), item["file"], item["line"]),
    )
    return {
        "rule_id": selected["rule_id"],
        "type": selected.get("type"),
        "file": selected["file"],
        "line": selected["line"],
        "severity": selected["severity"],
        "message": selected["message"],
        "priority": selected.get("priority"),
        "priority_score": selected.get("priority_score"),
        "source": {
            "kind": "deterministic_scanner_fallback",
            "origin": "deterministic_scanner",
            "sonarcloud": False,
            "note": (
                "Selected from NightOwl's verified deterministic scanner; "
                "this finding did not originate from SonarCloud."
            ),
        },
    }


def target_function_name(finding: dict) -> str | None:
    """Extract the function name reported by NW001."""
    match = LONG_FUNCTION.search(str(finding.get("message", "")))
    return match.group(1) if match else None


def source_ast_is_equivalent(before: str, after: str) -> bool:
    """Return whether two Python sources have identical AST semantics."""
    try:
        before_tree = ast.parse(before)
        after_tree = ast.parse(after)
    except (SyntaxError, ValueError, TypeError):
        return False
    return ast.dump(before_tree, include_attributes=False) == ast.dump(
        after_tree, include_attributes=False
    )


def function_lengths(source: str, filename: str = "<candidate>") -> dict[str, int]:
    """Map top-level/nested function names to their line counts."""
    tree = ast.parse(source, filename=filename)
    lengths = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            end = getattr(node, "end_lineno", node.lineno)
            lengths[node.name] = end - node.lineno + 1
    return lengths


def finding_is_resolved(
    finding: dict,
    source: str,
    remaining_issues: list[dict],
) -> dict:
    """Verify the selected long function still exists and now fits the limit."""
    function_name = target_function_name(finding)
    if function_name is None:
        return {
            "resolved": False,
            "error": "Selected NW001 finding does not identify a function name.",
        }
    try:
        lengths = function_lengths(source, str(finding.get("file")))
    except SyntaxError as error:
        return {
            "resolved": False,
            "error": f"Candidate source has a syntax error at line {error.lineno}.",
        }
    if function_name not in lengths:
        return {
            "resolved": False,
            "function": function_name,
            "error": "Candidate removed or renamed the reported function.",
        }
    still_reported = [
        issue for issue in remaining_issues
        if isinstance(issue, dict)
        and issue.get("rule_id") == "NW001"
        and target_function_name(issue) == function_name
    ]
    resolved = lengths[function_name] <= 50 and not still_reported
    return {
        "resolved": resolved,
        "function": function_name,
        "before_length": _finding_length(finding),
        "after_length": lengths[function_name],
        "remaining_rule_issues": still_reported,
        "error": None if resolved else "Reported function is still over the limit.",
    }


def _run_git(root: Path, args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        timeout=20,
        check=False,
    )


def _status_paths(root: Path) -> tuple[list[dict], str | None]:
    try:
        result = _run_git(root, ["status", "--porcelain=v1", "-z",
                                 "--untracked-files=all"])
    except (OSError, subprocess.TimeoutExpired) as error:
        return [], f"Git status check failed: {type(error).__name__}."
    if result.returncode != 0:
        return [], "Git status check failed."
    entries = result.stdout.decode("utf-8", errors="replace").split("\0")
    changes = []
    index = 0
    while index < len(entries):
        entry = entries[index]
        index += 1
        if not entry:
            continue
        if len(entry) < 4:
            return [], "Git status returned a malformed entry."
        status = entry[:2]
        path = entry[3:]
        changes.append({"status": status, "path": path})
        if "R" in status or "C" in status:
            if index < len(entries):
                changes.append({"status": status, "path": entries[index]})
                index += 1
    return changes, None


def inspect_candidate_diff(
    candidate_root: str | Path,
    target_file: str,
    before_sha256: str,
) -> dict:
    """Require exactly one safe modification to the selected target file."""
    root = Path(candidate_root).expanduser().resolve()
    errors = []
    if not is_editable_target_path(target_file):
        errors.append("Target file is protected or outside editable src/ paths.")
    changes, status_error = _status_paths(root)
    if status_error:
        errors.append(status_error)
    paths = [change["path"] for change in changes]
    if paths != [target_file]:
        errors.append(
            "Candidate changes must be exactly the selected target file; got: "
            + (", ".join(paths) if paths else "no changes")
        )
    for change in changes:
        if change["path"] != target_file:
            if is_protected_path(change["path"]):
                errors.append(f"Protected path was modified: {change['path']}")
            else:
                errors.append(f"Unrelated path was modified: {change['path']}")
        if change["status"] not in {" M", "M "}:
            errors.append(
                f"Target change must be a plain modification, not {change['status']!r}."
            )
    target_path = root.joinpath(*target_file.split("/"))
    if target_path.is_symlink() or not target_path.is_file():
        errors.append("Candidate target is missing, not regular, or a symlink.")
        after_bytes = b""
    else:
        try:
            resolved = target_path.resolve(strict=True)
            resolved.relative_to(root)
            after_bytes = resolved.read_bytes()
        except (OSError, ValueError):
            errors.append("Candidate target cannot be resolved inside the worktree.")
            after_bytes = b""
    if after_bytes and hashlib.sha256(after_bytes).hexdigest() == before_sha256:
        errors.append("Tirion produced no actual file modification.")
    try:
        after_text = after_bytes.decode("utf-8")
        ast.parse(after_text, filename=target_file)
    except UnicodeDecodeError:
        errors.append("Candidate target is not valid UTF-8.")
        after_text = ""
    except SyntaxError as error:
        errors.append(f"Candidate target has a Python syntax error at line {error.lineno}.")
        after_text = after_bytes.decode("utf-8", errors="replace")
    diff = ""
    if target_file in paths:
        try:
            diff_result = _run_git(root, ["diff", "--no-ext-diff", "--no-color",
                                          "--unified=3", "--", target_file])
            if diff_result.returncode == 0:
                diff = _redact_output(diff_result.stdout.decode("utf-8", errors="replace"))
            else:
                errors.append("Git diff inspection failed.")
        except (OSError, subprocess.TimeoutExpired) as error:
            errors.append(f"Git diff inspection failed: {type(error).__name__}.")
    if not diff.strip():
        errors.append("No non-empty diff was produced for the target file.")
    return {
        "safe": not errors,
        "errors": errors,
        "changed_paths": paths,
        "status_entries": changes,
        "diff": diff[:MAX_DIFF_CHARS],
    }
