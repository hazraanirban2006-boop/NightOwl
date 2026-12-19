
from datetime import datetime, timezone

from src.agents.review_parser import parse_review_output
from src.agents.omega_agent import run_omega_review
from src.quality.scanner import scan_repository
from src.reporting.report import generate_quality_report


def utc_now() -> str:
    """Return a timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc).isoformat()


def build_review_task() -> str:
    """Build the read-only Omega code review task."""

    return (
        "Read src/quality/prioritizer.py using workspace read tools. "
        "Review the actual file contents for correctness, edge cases, "
        "and maintainability. Do not modify any files. "
        "Return your response with a fenced JSON block using exactly "
        "these four fields: "
        "summary (string), "
        "files_reviewed (array of strings), "
        "findings (array of strings), "
        "recommendations (array of strings). "
        "Do not invent findings. If you cannot read the file, state "
        "that clearly and do not claim it was reviewed."
    )


def run_structured_omega_review(workspace: str) -> dict:
    """Execute Omega and return its structured review and audit data."""

    started_at = utc_now()

    omega_result = run_omega_review(
        task=build_review_task(),
        workspace=workspace,
    )

    finished_at = utc_now()
    parsed_review = parse_review_output(omega_result["output"])

    return {
        "status": omega_result["status"],
        "exit_code": omega_result["exit_code"],
        "session_id": omega_result.get("session_id"),
        "duration_ms": omega_result.get("duration_ms"),
        "started_at": started_at,
        "finished_at": finished_at,
        "structured": parsed_review["structured"],
        "review": parsed_review["review"],
        "parse_error": parsed_review["error"],
        "raw_output": omega_result["output"],
    }


def run_quality_workflow(
    repository_path: str,
    include_omega_review: bool = False,
) -> dict:
    """Execute NightOwl's repository quality workflow."""

    scan_result = scan_repository(repository_path)
    quality_report = generate_quality_report(scan_result)

    stages = [
        "repository_scan",
        "code_analysis",
        "issue_prioritization",
        "report_generation",
    ]

    if include_omega_review:
        quality_report["omega_review"] = run_structured_omega_review(
            scan_result["repository_path"]
        )
        stages.append("omega_code_review")

    quality_report["workflow"] = {
        "name": "nightowl-quality-workflow",
        "status": "completed",
        "stages": stages,
    }

    return quality_report
