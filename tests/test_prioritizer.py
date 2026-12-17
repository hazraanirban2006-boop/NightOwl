from src.quality.prioritizer import prioritize_issues


def test_prioritizes_high_severity_first():
    issues = [
        {"rule_id": "NW003", "severity": "low", "message": "TODO found"},
        {"rule_id": "NW001", "severity": "medium", "message": "Long function"},
        {"rule_id": "NW000", "severity": "high", "message": "Syntax error"},
    ]

    result = prioritize_issues(issues)

    assert [issue["rule_id"] for issue in result] == [
        "NW000",
        "NW001",
        "NW003",
    ]


def test_assigns_correct_priority_scores():
    issues = [
        {"severity": "high"},
        {"severity": "medium"},
        {"severity": "low"},
    ]

    result = prioritize_issues(issues)

    assert result[0]["priority"] == "critical"
    assert result[0]["priority_score"] == 100

    assert result[1]["priority"] == "high"
    assert result[1]["priority_score"] == 70

    assert result[2]["priority"] == "low"
    assert result[2]["priority_score"] == 30


def test_preserves_original_issue_details():
    issues = [
        {
            "rule_id": "NW003",
            "severity": "low",
            "message": "TODO found",
            "file": "example.py",
            "line": 5,
        }
    ]

    result = prioritize_issues(issues)

    assert result[0]["rule_id"] == "NW003"
    assert result[0]["message"] == "TODO found"
    assert result[0]["file"] == "example.py"
    assert result[0]["line"] == 5


def test_handles_unknown_severity():
    issues = [
        {"rule_id": "NW999", "severity": "unknown"}
    ]

    result = prioritize_issues(issues)

    assert result[0]["priority"] == "low"
    assert result[0]["priority_score"] == 30


def test_handles_empty_issue_list():
    assert prioritize_issues([]) == []