"""Strict workflow evidence schemas for inline Tirion and Omega reviews.

Tirion evidence records NightOwl's source handoff, not Tirion workspace reads:

* ``source_manifest`` is a list of exact repository-relative paths, SHA-256
  digests of the UTF-8 bytes, and the exact decoded source strings supplied.
* ``handoff`` records stdin transport, the literal ``--prompt -`` option, and
  a digest over the ordered path/hash manifest.
* ``task_request`` records one accepted, settled Ollama task-lane request.
* ``review`` contains Tirion's nonempty final text. Its file coverage comes
  from the validated source handoff, never a model ``files_reviewed`` claim.

This validator checks structure and consistency; it does not authenticate a
caller or create independent audit events. Omega retains its structured review
schema and session/exit-code checks.
"""

import hashlib
import json
import re
from datetime import datetime


SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{7,127}$")
_SEGMENT = r"[A-Za-z0-9_ .-]+"
RELATIVE_PATH = re.compile(
    rf"^(?!/)(?![A-Za-z]:)(?!.*(?:^|/)\.\.(?:/|$))"
    rf"{_SEGMENT}(?:/{_SEGMENT})*$"
)
SHA256 = re.compile(r"^[0-9a-f]{64}$")
TIRION_FIELDS = {
    "status", "session_id", "exit_code", "started_at", "finished_at",
    "duration_ms", "requested_files", "source_manifest", "handoff",
    "task_request", "review",
}
SOURCE_FIELDS = {"path", "sha256", "content"}
HANDOFF_FIELDS = {"transport", "prompt_option", "manifest_sha256"}
TASK_REQUEST_FIELDS = {
    "lane", "request_count", "provider", "provider_profile", "model",
    "response_accepted", "settlement", "input_tokens", "output_tokens",
}
TIRION_REVIEW_FIELDS = {"status", "text"}
OMEGA_FIELDS = {"status", "session_id", "exit_code", "review"}
OMEGA_REVIEW_FIELDS = {
    "structured", "summary", "files_reviewed", "findings", "recommendations",
}


def _fail(message: str):
    return None, message


def _keys(value: dict, expected: set[str], label: str) -> str | None:
    missing = expected - value.keys()
    extra = value.keys() - expected
    if missing:
        return f"{label} missing required fields: {', '.join(sorted(missing))}"
    if extra:
        return f"{label} contains unsupported fields: {', '.join(sorted(extra))}"
    return None


def is_repository_relative_path(value: object) -> bool:
    """Return whether value is a normalized POSIX repository-relative path."""
    return (
        isinstance(value, str)
        and bool(value)
        and "\\" not in value
        and RELATIVE_PATH.fullmatch(value) is not None
        and all(part not in {"", ".", ".."} for part in value.split("/"))
    )


def calculate_source_manifest_digest(manifest: list[dict]) -> str:
    """Hash the ordered paths and source hashes in a handoff manifest."""
    identity = [{"path": item["path"], "sha256": item["sha256"]} for item in manifest]
    canonical = json.dumps(identity, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _valid_session(value: object) -> bool:
    return isinstance(value, str) and SESSION_ID.fullmatch(value) is not None


def _valid_timestamp(value: object, label: str):
    if not isinstance(value, str) or not value.strip():
        return f"{label} must be a nonempty ISO timestamp"
    try:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return f"{label} must be a valid ISO timestamp"
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        return f"{label} must include a timezone"
    return timestamp


def _validate_string_list(value: object, label: str, *, nonempty: bool = False):
    if not isinstance(value, list) or (nonempty and not value):
        return f"{label} must be {'a nonempty' if nonempty else 'a'} list"
    if any(not isinstance(item, str) for item in value):
        return f"{label} must contain only strings"
    return None


def _validate_source_manifest(manifest: object, requested: list[str]):
    if not isinstance(manifest, list) or not manifest:
        return _fail("Tirion source_manifest must be a nonempty list")

    paths = []
    normalized = []
    for index, item in enumerate(manifest):
        label = f"Tirion source_manifest[{index}]"
        if not isinstance(item, dict):
            return _fail(f"{label} must be an object")
        error = _keys(item, SOURCE_FIELDS, label)
        if error:
            return _fail(error)
        path = item["path"]
        if not is_repository_relative_path(path):
            return _fail(f"{label}.path must be a repository-relative POSIX path")
        if not isinstance(item["content"], str):
            return _fail(f"{label}.content must be a string")
        digest = item["sha256"]
        if not isinstance(digest, str) or SHA256.fullmatch(digest) is None:
            return _fail(f"{label}.sha256 must be a lowercase SHA-256 digest")
        actual_digest = hashlib.sha256(item["content"].encode("utf-8")).hexdigest()
        if actual_digest != digest:
            return _fail(f"{label}.sha256 does not match the supplied source content")
        paths.append(path)
        normalized.append({"path": path, "sha256": digest, "content": item["content"]})

    if len(paths) != len(set(paths)):
        return _fail("Tirion source_manifest contains duplicate paths")
    if paths != requested:
        return _fail("Tirion source_manifest paths do not exactly match requested_files")
    return normalized, None


def _validate_tirion_review(review: object):
    if not isinstance(review, dict):
        return _fail("Tirion review must be an object")
    error = _keys(review, TIRION_REVIEW_FIELDS, "Tirion review")
    if error:
        return _fail(error)
    if review["status"] != "completed":
        return _fail("Tirion review status must be completed")
    if not isinstance(review["text"], str) or not review["text"].strip():
        return _fail("Tirion review text must be a nonempty string")
    return review, None


def validate_tirion_evidence(tirion: object, expected_files: list[str] | None = None):
    """Validate completed Tirion execution and an exact inline source handoff."""
    if not isinstance(tirion, dict):
        return _fail("Tirion evidence must be an object")
    error = _keys(tirion, TIRION_FIELDS, "Tirion evidence")
    if error:
        return _fail(error)
    if tirion["status"] != "completed":
        return _fail("Tirion status must be completed")
    if not _valid_session(tirion["session_id"]):
        return _fail("Tirion session_id is empty or invalid")
    if type(tirion["exit_code"]) is not int or tirion["exit_code"] != 0:
        return _fail("Tirion exit_code must be integer zero")
    if type(tirion["duration_ms"]) is not int or tirion["duration_ms"] < 0:
        return _fail("Tirion duration_ms must be a nonnegative integer")

    started = _valid_timestamp(tirion["started_at"], "Tirion started_at")
    if isinstance(started, str):
        return _fail(started)
    finished = _valid_timestamp(tirion["finished_at"], "Tirion finished_at")
    if isinstance(finished, str):
        return _fail(finished)
    if finished < started:
        return _fail("Tirion finished_at precedes started_at")

    requested = tirion["requested_files"]
    error = _validate_string_list(requested, "Tirion requested_files", nonempty=True)
    if error:
        return _fail(error)
    if any(not is_repository_relative_path(path) for path in requested):
        return _fail("Tirion requested_files contains an invalid relative path")
    if len(requested) != len(set(requested)):
        return _fail("Tirion requested_files contains duplicate paths")
    if expected_files is not None:
        if not isinstance(expected_files, list) or any(
            not is_repository_relative_path(path) for path in expected_files
        ):
            return _fail("Expected Tirion files must be repository-relative paths")
        if requested != expected_files:
            return _fail("Tirion requested_files do not match the workflow's requested files")

    manifest, error = _validate_source_manifest(tirion["source_manifest"], requested)
    if error:
        return None, error

    handoff = tirion["handoff"]
    if not isinstance(handoff, dict):
        return _fail("Tirion handoff must be an object")
    error = _keys(handoff, HANDOFF_FIELDS, "Tirion handoff")
    if error:
        return _fail(error)
    if handoff["transport"] != "stdin" or handoff["prompt_option"] != "--prompt -":
        return _fail("Tirion handoff must use stdin with --prompt -")
    if handoff["manifest_sha256"] != calculate_source_manifest_digest(manifest):
        return _fail("Tirion handoff manifest digest does not match source_manifest")

    request = tirion["task_request"]
    if not isinstance(request, dict):
        return _fail("Tirion task_request must be an object")
    error = _keys(request, TASK_REQUEST_FIELDS, "Tirion task_request")
    if error:
        return _fail(error)
    if request["lane"] != "task" or type(request["request_count"]) is not int or request["request_count"] != 1:
        return _fail("Tirion must demonstrate exactly one task-lane request")
    if (request["provider"], request["provider_profile"], request["model"]) != (
        "ollama", "ollama", "qwen2.5-coder:3b"
    ):
        return _fail("Tirion task request must use local Ollama profile/model")
    if request["response_accepted"] is not True or request["settlement"] != "settled":
        return _fail("Tirion task request was not accepted and settled")
    for field in ("input_tokens", "output_tokens"):
        if type(request[field]) is not int or request[field] < 0:
            return _fail(f"Tirion task_request.{field} must be a nonnegative integer")

    review, error = _validate_tirion_review(tirion["review"])
    if error:
        return None, error
    return {**tirion, "source_manifest": manifest, "review": review}, None


def _validate_omega_review(review: object):
    if not isinstance(review, dict):
        return _fail("Omega review must be an object")
    error = _keys(review, OMEGA_REVIEW_FIELDS, "Omega review")
    if error:
        return _fail(error)
    if review["structured"] is not True:
        return _fail("Omega review.structured must be true")
    if not isinstance(review["summary"], str) or not review["summary"].strip():
        return _fail("Omega review.summary must be a nonempty string")
    for field in ("files_reviewed", "findings", "recommendations"):
        error = _validate_string_list(review[field], f"Omega review.{field}")
        if error:
            return _fail(error)
    if any(not is_repository_relative_path(path) for path in review["files_reviewed"]):
        return _fail("Omega review.files_reviewed contains an invalid relative path")
    if len(review["files_reviewed"]) != len(set(review["files_reviewed"])):
        return _fail("Omega review.files_reviewed contains duplicate paths")
    return review, None


def validate_omega_evidence(omega: object, expected_files: list[str] | None = None):
    """Validate Omega completion and, when supplied, exact file coverage.

    ``files_reviewed`` remains part of Omega's existing structured review
    schema. In combined validation its paths must exactly cover the files
    requested from Tirion by the workflow; unrelated and duplicate paths
    cannot make coverage appear complete.
    """
    if not isinstance(omega, dict):
        return _fail("Omega evidence must be an object")
    error = _keys(omega, OMEGA_FIELDS, "Omega evidence")
    if error:
        return _fail(error)
    if omega["status"] != "completed":
        return _fail("Omega status must be completed")
    if not _valid_session(omega["session_id"]):
        return _fail("Omega session_id is empty or invalid")
    if type(omega["exit_code"]) is not int or omega["exit_code"] != 0:
        return _fail("Omega exit_code must be integer zero")
    review, error = _validate_omega_review(omega["review"])
    if error:
        return None, error
    if expected_files is not None:
        if not isinstance(expected_files, list) or not expected_files:
            return _fail("Expected Omega files must be a nonempty list")
        if any(not is_repository_relative_path(path) for path in expected_files):
            return _fail("Expected Omega files must be repository-relative paths")
        if len(expected_files) != len(set(expected_files)):
            return _fail("Expected Omega files contain duplicate paths")
        reviewed = review["files_reviewed"]
        if set(reviewed) != set(expected_files):
            missing = sorted(set(expected_files) - set(reviewed))
            unrelated = sorted(set(reviewed) - set(expected_files))
            details = []
            if missing:
                details.append(f"missing requested paths: {', '.join(missing)}")
            if unrelated:
                details.append(f"unrequested paths: {', '.join(unrelated)}")
            return _fail("Omega review.files_reviewed does not exactly cover requested files (" + "; ".join(details) + ")")
    return {**omega, "review": review}, None


def validate_agent_evidence(event: object, expected_tirion_files: list[str] | None = None):
    """Validate combined Tirion handoff and Omega review evidence."""
    if not isinstance(event, dict):
        return _fail("Combined evidence must be an object")
    error = _keys(event, {"tirion_evidence", "omega_evidence"}, "Combined evidence")
    if error:
        return _fail(error)
    tirion, error = validate_tirion_evidence(
        event["tirion_evidence"], expected_files=expected_tirion_files
    )
    if error:
        return None, error
    # Tirion's validated request is the workflow's authoritative source list.
    # Require Omega to cover those same files; model text and unrelated paths
    # cannot substitute for the requested coverage.
    omega, error = validate_omega_evidence(
        event["omega_evidence"], expected_files=tirion["requested_files"]
    )
    if error:
        return None, error
    return {"tirion_evidence": tirion, "omega_evidence": omega}, None
