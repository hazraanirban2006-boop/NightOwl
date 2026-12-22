from datetime import datetime, timezone


def generate_quality_report(scan_result: dict) -> dict:
    """Generate a structured quality report from scanner results."""

    issues = scan_result.get("quality_issues", [])

    severity_counts = {
        "high": 0,
        "medium": 0,
        "low": 0,
    }

    priority_counts = {
        "critical": 0,
        "high": 0,
        "low": 0,
    }

    for issue in issues:
        severity = issue.get("severity", "low").lower()
        priority = issue.get("priority", "low").lower()

        if severity in severity_counts:
            severity_counts[severity] += 1

        if priority in priority_counts:
            priority_counts[priority] += 1

    return {
        "project": "NightOwl",
        "repository": scan_result.get("repository"),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "scan_summary": {
            "total_files": scan_result.get("total_files", 0),
            "total_issues": len(issues),
            "severity_counts": severity_counts,
            "priority_counts": priority_counts,
            "truncated": scan_result.get("truncated", False),
        },
        "issues": issues,
        "deterministic_quality_issues": issues,
    }
