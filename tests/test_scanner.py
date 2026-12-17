
import subprocess

import pytest

from src.quality.scanner import scan_repository


def create_git_repo(path):
    path.mkdir()
    subprocess.run(
        ["git", "init", str(path)],
        check=True,
        capture_output=True,
        text=True,
    )
    return path


def test_scans_supported_files(tmp_path):
    repo = create_git_repo(tmp_path / "sample-repo")

    (repo / "main.py").write_text("print('hello')")
    (repo / "App.java").write_text("class App {}")
    (repo / "notes.txt").write_text("ignored")

    result = scan_repository(str(repo))

    assert result["repository"] == "sample-repo"
    assert result["total_files"] == 2
    assert result["language_counts"]["Python"] == 1
    assert result["language_counts"]["Java"] == 1
    assert result["read_only"] is True


def test_ignores_excluded_directories(tmp_path):
    repo = create_git_repo(tmp_path / "excluded-repo")

    venv = repo / ".venv"
    venv.mkdir()
    (venv / "ignored.py").write_text("print('ignore me')")

    (repo / "main.py").write_text("print('include me')")

    result = scan_repository(str(repo))

    assert result["total_files"] == 1
    assert result["files"][0]["path"] == "main.py"


def test_rejects_non_git_directory(tmp_path):
    folder = tmp_path / "not-a-repo"
    folder.mkdir()

    with pytest.raises(ValueError, match="not a Git repository"):
        scan_repository(str(folder))


def test_rejects_invalid_directory(tmp_path):
    missing = tmp_path / "missing"

    with pytest.raises(ValueError, match="valid directory"):
        scan_repository(str(missing))

def test_reports_truncated_scan(tmp_path, monkeypatch):
    import src.quality.scanner as scanner

    repo = create_git_repo(tmp_path / "large-repo")

    for name in ["a.py", "b.py", "c.py"]:
        (repo / name).write_text("print('test')")

    monkeypatch.setattr(scanner, "MAX_FILES", 2)

    result = scan_repository(str(repo))

    assert result["total_files"] == 2
    assert result["truncated"] is True


def test_exact_file_limit_is_not_truncated(tmp_path, monkeypatch):
    import src.quality.scanner as scanner

    repo = create_git_repo(tmp_path / "exact-repo")

    for name in ["a.py", "b.py"]:
        (repo / name).write_text("print('test')")

    monkeypatch.setattr(scanner, "MAX_FILES", 2)

    result = scan_repository(str(repo))

    assert result["total_files"] == 2
    assert result["truncated"] is False
def test_scanner_reports_python_quality_issues(tmp_path):
    repo = create_git_repo(tmp_path / "quality-repo")

    source_file = repo / "example.py"
    source_file.write_text(
        "# TODO: implement this feature\n"
        "print('Hello NightOwl')\n",
        encoding="utf-8",
    )

    result = scan_repository(str(repo))

    assert len(result["quality_issues"]) >= 1

    todo_issue = next(
        issue
        for issue in result["quality_issues"]
        if issue["rule_id"] == "NW003"
    )

    assert todo_issue["file"] == "example.py"
