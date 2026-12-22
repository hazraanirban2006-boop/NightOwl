from src.reporting.report import generate_quality_report


def test_generates_report_summary():
    scan_result = {
        "repository": "NightOwl",
        "total_files": 10,
        "truncated": False,
        "quality_issues": [
            {"rule_id": "NW000", "severity": "high",
             "priority": "critical"},
            {"rule_id": "NW001", "severity": "medium",
             "priority": "high"},
            {"rule_id": "NW003", "severity": "low",
             "priority": "low"},
        ],
    }

    report = generate_quality_report(scan_result)

    summary = report["scan_summary"]

    assert report["project"] == "NightOwl"
    assert report["repository"] == "NightOwl"
    assert summary["total_files"] == 10
    assert summary["total_issues"] == 3


def test_counts_severity_correctly():
    scan_result = {
        "quality_issues": [
            {"severity": "high"},
            {"severity": "high"},
            {"severity": "medium"},
            {"severity": "low"},
        ]
    }

    report = generate_quality_report(scan_result)

    assert report["scan_summary"]["severity_counts"] == {
        "high": 2,
        "medium": 1,
        "low": 1,
    }


def test_counts_priorities_correctly():
    scan_result = {
        "quality_issues": [
            {"priority": "critical"},
            {"priority": "high"},
            {"priority": "high"},
            {"priority": "low"},
        ]
    }

    report = generate_quality_report(scan_result)

    assert report["scan_summary"]["priority_counts"] == {
        "critical": 1,
        "high": 2,
        "low": 1,
    }


def test_handles_empty_report():
    report = generate_quality_report({})

    assert report["scan_summary"]["total_issues"] == 0
    assert report["scan_summary"]["total_files"] == 0
    assert report["issues"] == []
    assert report["deterministic_quality_issues"] == []
