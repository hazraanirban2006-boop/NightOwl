
from src.quality.scanner import scan_repository
from src.reporting.report import generate_quality_report


def run_quality_workflow(repository_path: str) -> dict:
    """
    Execute the NightOwl repository quality workflow.

    Stages:
    1. Scan the repository.
    2. Analyze source code.
    3. Prioritize detected issues.
    4. Generate the quality report.
    """

    scan_result = scan_repository(repository_path)

    quality_report = generate_quality_report(scan_result)

    quality_report["workflow"] = {
        "name": "nightowl-quality-workflow",
        "status": "completed",
        "stages": [
            "repository_scan",
            "code_analysis",
            "issue_prioritization",
            "report_generation",
        ],
    }

    return quality_report
