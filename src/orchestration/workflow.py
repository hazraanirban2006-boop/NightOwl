
from datetime import datetime, timezone

from src.agents.review_parser import parse_review_output
from src.agents.evidence import validate_agent_evidence, validate_tirion_evidence
from src.agents.tirion_agent import (
    MAX_INLINE_SOURCE_BYTES,
    format_source_manifest,
    run_tirion_task,
)
from src.agents.omega_agent import run_omega_review
from src.quality.scanner import scan_repository
from src.quality.sonarqube import (
    run_sonarqube_cloud_analysis,
    sonarqube_preflight,
    validate_sonarqube_evidence,
)
from src.remediation.workflow import run_bounded_remediation
from src.reporting.report import generate_quality_report


def utc_now() -> str:
    """Return a timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc).isoformat()


def _extract_omega_error(status: str | None, raw_output: str) -> str:
    """Return Omega's real process/runtime diagnostic without masking it as JSON parse error."""
    diagnostic_lines = [
        line.strip()
        for line in raw_output.splitlines()
        if line.strip().startswith("omega-agents:")
        and not line.strip().startswith("omega-agents: session ")
    ]
    if diagnostic_lines:
        return "; ".join(diagnostic_lines)
    stripped = raw_output.strip()
    if stripped:
        return stripped[-500:]
    return f"Omega execution status was {status!r}."


def build_review_task(
    requested_files: list[str] | None = None,
    source_manifest: list[dict] | None = None,
) -> str:
    """Build the read-only Omega code review task for inline verified source."""

    if source_manifest:
        paths = [item["path"] for item in source_manifest]
    else:
        paths = requested_files or ["src/quality/prioritizer.py"]
    file_scope = ", ".join(paths)

    instructions = (
        f"Review only the inline source content supplied below for these "
        f"repository-relative files: {file_scope}. "
        "Do not use tools, call any workspace-reading or search tool, "
        "access the workspace, or modify any files. "
        "Trace relevant boundary inputs through the actual code before "
        "concluding. For collection inputs, consider empty collections "
        "where applicable. Check division, indexing, lookups, and other "
        "operations that can fail on boundary inputs. "
        "Report concrete correctness defects in findings; do not use "
        "findings merely to describe code. For each defect, state the "
        "triggering input or condition, the actual impact, and the affected "
        "repository-relative file path. Include an exact source line number "
        "only when it can be established from the supplied source; otherwise "
        "omit the line number. Use recommendations for specific corrective "
        "actions, and do not put a defect only in recommendations. If you "
        "find no concrete correctness defect, include the explicit statement "
        "'No concrete correctness defect found.' in findings. "
        "Do not invent defects when the actual code handles a boundary case "
        "safely. "
        "Return only a fenced JSON block using exactly these four top-level fields: "
        "summary (string), files_reviewed (array of strings), "
        "findings (array of strings), recommendations (array of strings). "
        f"Set files_reviewed to exactly the supplied repository-relative paths: {file_scope}. "
        "Do not include prose outside the JSON block. Do not invent findings or line numbers."
    )
    if not source_manifest:
        return instructions
    sections = [instructions, *format_source_manifest(source_manifest)]
    return "\n\n".join(sections)


def run_structured_omega_review(
    workspace: str,
    requested_files: list[str] | None = None,
    source_manifest: list[dict] | None = None,
) -> dict:
    """Execute Omega and return its structured review and audit data."""

    started_at = utc_now()

    omega_result = run_omega_review(
        task=build_review_task(requested_files, source_manifest=source_manifest),
        workspace=workspace,
        timeout_seconds=360,
    )

    finished_at = utc_now()
    omega_status = omega_result.get("status")
    raw_output = omega_result.get("output", "")

    if omega_status == "completed":
        parsed_review = parse_review_output(raw_output)
        structured_review = parsed_review["review"]
        if structured_review is not None:
            structured_review = {**structured_review, "structured": True}
        structured = parsed_review["structured"]
        parse_error = parsed_review["error"]
        error = None
    else:
        structured_review = None
        structured = False
        parse_error = None
        error = _extract_omega_error(omega_status, raw_output)

    return {
        "status": omega_status,
        "exit_code": omega_result.get("exit_code"),
        "session_id": omega_result.get("session_id"),
        "duration_ms": omega_result.get("duration_ms"),
        "started_at": started_at,
        "finished_at": finished_at,
        "structured": structured,
        "review": structured_review,
        "parse_error": parse_error,
        "error": error,
        "raw_output": raw_output,
    }


def build_tirion_review_task(files: list[dict | str]) -> tuple[str, list[str]]:
    """Build a review request for the source content supplied inline."""
    requested_files = [
        item if isinstance(item, str) else item["path"] for item in files
    ]
    return (
        "Review the complete source content supplied inline for a concise "
        "code-quality assessment. Cite exact line numbers for genuine issues. "
        "If no clear issue exists, say so. Do not use tools, access workspace "
        "files, modify files, or invent findings.",
        requested_files,
    )


def run_structured_tirion_review(workspace: str, files: list[dict]) -> dict:
    """Execute Tirion and validate its inline source handoff and review."""
    started_at = utc_now()
    task, requested_files = build_tirion_review_task(files)
    try:
        result = run_tirion_task(
            task=task,
            workspace=workspace,
            requested_files=requested_files,
        )
    except Exception as error:
        finished_at = utc_now()
        return {
            "status": "failed",
            "session_id": None,
            "exit_code": None,
            "duration_ms": None,
            "started_at": started_at,
            "finished_at": finished_at,
            "structured": False,
            "reviewed_files": [],
            "requested_files": requested_files,
            "missing_files": requested_files,
            "tool_evidence": False,
            "source_handoff_evidence": False,
            "evidence_kind": "inline_source_manifest",
            "source_manifest": [],
            "verified_source_files": [],
            "verified_read_files": [],
            "review": None,
            "review_output": "",
            "raw_output": "",
            "error": f"Tirion adapter raised {type(error).__name__}: {error}",
        }
    finished_at = utc_now()

    if not isinstance(result, dict):
        result = {}
    result_json = result.get("result_json")
    if not isinstance(result_json, dict):
        result_json = {}
    audit = result.get("evidence")
    evidence, evidence_error = validate_tirion_evidence(
        audit,
        expected_files=requested_files,
    )
    source_files = [item["path"] for item in evidence["source_manifest"]] if evidence else []
    review = evidence["review"] if evidence else None
    review_text = review["text"] if review else result.get("review_text", "")
    if not isinstance(review_text, str):
        review_text = ""
    tirion_valid = (
        evidence is not None
        and result.get("status") == "completed"
        and result.get("session_id") == evidence["session_id"]
        and result.get("exit_code") == 0
    )
    error_details = result.get("error")
    if not tirion_valid:
        # Keep the agent's concrete process diagnostic (for example, its own
        # timeout/cancellation reason) while retaining validator failure in
        # evidence_error. The evidence validator remains fail-closed.
        error_details = (
            error_details
            or evidence_error
            or "Tirion execution evidence is incomplete."
        )
    status = "completed" if tirion_valid else (result.get("status") or "blocked")
    missing_files = sorted(set(requested_files) - set(source_files))

    return {
        "status": status,
        "session_id": result.get("session_id"),
        "exit_code": result.get("exit_code"),
        "duration_ms": result.get("duration_ms"),
        "started_at": result.get("started_at", started_at),
        "finished_at": result.get("finished_at", finished_at),
        "structured": False,
        "reviewed_files": [],
        "verified_read_files": [],
        "verified_source_files": source_files,
        "source_coverage_files": source_files,
        "evidence_kind": "inline_source_manifest",
        "requested_files": requested_files,
        "missing_files": missing_files,
        # Compatibility fields are kept truthful: no Tirion workspace tools
        # or independent file-read audit events exist for inline-source runs.
        "tool_evidence": False,
        "source_handoff_evidence": tirion_valid,
        "evidence_error": evidence_error,
        "evidence": audit,
        "review": review,
        "review_output": review_text,
        "raw_output": result.get("output", ""),
        "raw_stdout": result.get("stdout", ""),
        "raw_stderr": result.get("stderr", ""),
        "outcome": result.get("outcome"),
        "task_request": result.get("task_request"),
        "usage": result_json.get("usage", {}),
        "tools": result_json.get("tools", {}),
        "execution_result": result_json,
        "source_manifest": result.get("source_manifest", []),
        "error": error_details,
    }


def run_quality_workflow(
    repository_path: str,
    *,
    enable_remediation: bool = False,
) -> dict:
    """Execute NightOwl's repository quality workflow.

    Remediation is disabled by default and only runs when
    ``enable_remediation=True`` is explicitly passed. Monitoring cycles
    never enable remediation unless a separately authorized configuration
    does so.
    """

    scan_result = scan_repository(repository_path)
    quality_report = generate_quality_report(scan_result)
    preflight = sonarqube_preflight(scan_result["repository_path"])
    quality_report["sonarqube_preflight"] = preflight
    if preflight.get("ready") is not True:
        quality_report["workflow"] = {
            "name": "nightowl-quality-workflow",
            "status": "failed",
            "failed_stage": "sonarqube_preflight",
            "stages": [
                "repository_scan", "code_analysis", "issue_prioritization",
                "report_generation", "sonarqube_preflight",
            ],
        }
        return quality_report

    production_sources = [
        item for item in scan_result["files"]
        if isinstance(item, dict) and isinstance(item.get("path"), str)
        and item["path"].startswith("src/quality/")
    ]
    if not production_sources:
        production_sources = [
            item for item in scan_result["files"]
            if isinstance(item, dict) and isinstance(item.get("path"), str)
            and item["path"].startswith("src/")
        ]
    source_candidates = sorted(
        (
            item for item in production_sources
            if type(item.get("size_bytes")) is int
            and 0 < item["size_bytes"] <= MAX_INLINE_SOURCE_BYTES
        ),
        key=lambda item: (-item["size_bytes"], item["path"]),
    )
    requested_files = []
    selected_bytes = 0
    for item in source_candidates:
        if selected_bytes + item["size_bytes"] <= MAX_INLINE_SOURCE_BYTES:
            requested_files.append(item["path"])
            selected_bytes += item["size_bytes"]
    omitted_files = sorted(
        item["path"] for item in scan_result["files"]
        if isinstance(item, dict) and isinstance(item.get("path"), str)
        and item["path"].startswith("src/")
        and item["path"] not in requested_files
    )
    quality_report["agent_review_scope"] = {
        "limit_bytes": MAX_INLINE_SOURCE_BYTES,
        "selected_bytes_from_scan": selected_bytes,
        "tirion_requested_files": requested_files,
        "omitted_source_files": omitted_files,
        "scope_kind": (
            "bounded_quality_module_subset" if production_sources
            else "bounded_src_subset"
        ),
    }

    tirion_review = run_structured_tirion_review(
        scan_result["repository_path"], requested_files
    )
    quality_report["tirion_review"] = tirion_review
    tirion_ok = (
        tirion_review["status"] == "completed"
        and tirion_review["source_handoff_evidence"]
        and bool(tirion_review["review_output"].strip())
    )
    if not tirion_ok:
        quality_report["workflow"] = {
            "name": "nightowl-quality-workflow",
            "status": "failed",
            "failed_stage": "tirion_review",
            "stages": [
                "repository_scan",
                "code_analysis",
                "issue_prioritization",
                "report_generation",
                "tirion_review",
            ],
        }
        return quality_report

    stages = [
        "repository_scan",
        "code_analysis",
        "issue_prioritization",
        "report_generation",
        "tirion_review",
    ]

    omega_review = run_structured_omega_review(
        scan_result["repository_path"],
        requested_files,
        source_manifest=tirion_review["source_manifest"],
    )
    quality_report["omega_review"] = omega_review
    stages.append("omega_code_review")

    if omega_review.get("status") != "completed":
        quality_report["evidence_validation"] = {
            "tirion_valid": True,
            "omega_valid": False,
            "combined_valid": False,
            "error": (
                omega_review.get("error")
                or omega_review.get("parse_error")
                or f"Omega execution status was {omega_review.get('status')!r}."
            ),
            "requested_files": requested_files,
            "supplied_source_files": tirion_review["verified_source_files"],
            "verified_source_files": tirion_review["verified_source_files"],
            "verified_read_files": [],
            "tirion_review_text_present": bool(tirion_review["review_output"].strip()),
            "omega_review_files": (
                omega_review.get("review") or {}
            ).get("files_reviewed", []),
        }
        quality_report["workflow"] = {
            "name": "nightowl-quality-workflow",
            "status": "failed",
            "failed_stage": "omega_code_review",
            "stages": stages,
        }
        return quality_report

    tirion_evidence = tirion_review.get("evidence")
    omega_evidence = {
        "status": omega_review.get("status"),
        "session_id": omega_review.get("session_id"),
        "exit_code": omega_review.get("exit_code"),
        "review": omega_review.get("review"),
    }
    combined, combined_error = validate_agent_evidence({
        "tirion_evidence": tirion_evidence,
        "omega_evidence": omega_evidence,
    }, expected_tirion_files=tirion_review["requested_files"])
    quality_report["evidence_validation"] = {
        "tirion_valid": True,
        "omega_valid": combined is not None,
        "combined_valid": combined is not None,
        "error": combined_error,
        "requested_files": tirion_review["requested_files"],
        "supplied_source_files": tirion_review["verified_source_files"],
        "verified_source_files": tirion_review["verified_source_files"],
        "verified_read_files": [],
        "tirion_review_text_present": bool(tirion_review["review_output"].strip()),
        "omega_review_files": (
            omega_review.get("review") or {}
        ).get("files_reviewed", []),
    }
    if combined is None:
        quality_report["workflow"] = {
            "name": "nightowl-quality-workflow",
            "status": "failed",
            "failed_stage": "agent_evidence_validation",
            "stages": stages,
        }
        return quality_report

    sonarqube = run_sonarqube_cloud_analysis(
        scan_result["repository_path"],
        expected_revision=preflight["revision"],
    )
    quality_report["sonarqube"] = sonarqube
    sonar_evidence, sonar_error = validate_sonarqube_evidence(sonarqube)
    quality_report["evidence_validation"]["sonarqube_valid"] = sonar_evidence is not None
    quality_report["evidence_validation"]["sonarqube_error"] = sonar_error
    stages.append("sonarqube_cloud_quality_gate")
    if sonar_evidence is None:
        quality_report["workflow"] = {
            "name": "nightowl-quality-workflow",
            "status": "failed",
            "failed_stage": "sonarqube_cloud_quality_gate",
            "stages": stages,
        }
        return quality_report

    if enable_remediation:
        try:
            remediation = run_bounded_remediation(
                scan_result["repository_path"],
                rule_id="NW001",
            )
        except Exception as error:
            remediation = {
                "workflow": "nightowl-bounded-remediation",
                "status": "error",
                "accepted": False,
                "rejected_stage": None,
                "rejection_reasons": [],
                "error": f"{type(error).__name__}: {error}",
            }
            stages.append("bounded_remediation_error")
        else:
            if isinstance(remediation, dict) and remediation.get("accepted") is True:
                stages.append("bounded_remediation_accepted")
            elif isinstance(remediation, dict):
                stages.append("bounded_remediation_rejected")
            else:
                remediation = {
                    "workflow": "nightowl-bounded-remediation",
                    "status": "error",
                    "accepted": False,
                    "rejected_stage": None,
                    "rejection_reasons": [],
                    "error": (
                        "Remediation returned unexpected type: "
                        f"{type(remediation).__name__}."
                    ),
                }
                stages.append("bounded_remediation_error")
        quality_report["remediation"] = remediation
    else:
        quality_report["remediation"] = {
            "workflow": "nightowl-bounded-remediation",
            "status": "skipped",
            "accepted": False,
            "rejected_stage": None,
            "rejection_reasons": [],
            "reason": (
                "Remediation is disabled by default; enable with "
                "enable_remediation=True."
            ),
        }
        stages.append("bounded_remediation_skipped")

    quality_report["workflow"] = {
        "name": "nightowl-quality-workflow",
        "status": "completed",
        "stages": stages,
    }

    return quality_report
