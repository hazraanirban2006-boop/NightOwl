
from src.orchestration.workflow import run_quality_workflow


def test_workflow_completes_successfully(monkeypatch):
    scan_result = {
        "repository": "sample",
        "total_files": 2,
        "quality_issues": [],
        "truncated": False,
    }

    expected_report = {
        "project": "NightOwl",
        "repository": "sample",
        "scan_summary": {
            "total_files": 2,
            "total_issues": 0,
        },
        "issues": [],
    }

    def fake_scan(path):
        assert path == "sample-repo"
        return scan_result

    def fake_report(result):
        assert result == scan_result
        return expected_report.copy()

    monkeypatch.setattr(
        "src.orchestration.workflow.scan_repository",
        fake_scan,
    )
    monkeypatch.setattr(
        "src.orchestration.workflow.generate_quality_report",
        fake_report,
    )

    result = run_quality_workflow("sample-repo")

    assert result["workflow"]["status"] == "completed"
    assert result["workflow"]["name"] == "nightowl-quality-workflow"
    assert len(result["workflow"]["stages"]) == 4


def test_workflow_propagates_scanner_errors(monkeypatch):
    def failing_scan(path):
        raise ValueError("Invalid repository")

    monkeypatch.setattr(
        "src.orchestration.workflow.scan_repository",
        failing_scan,
    )

    import pytest

    with pytest.raises(ValueError, match="Invalid repository"):
        run_quality_workflow("invalid-repo")
