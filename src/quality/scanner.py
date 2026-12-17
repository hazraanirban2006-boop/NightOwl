
from src.quality.rules import analyze_python_file
from src.quality.prioritizer import prioritize_issues
import os
import subprocess
from pathlib import Path

SUPPORTED_FILES = {
    ".py": "Python",
    ".java": "Java",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".go": "Go",
    ".rs": "Rust",
    ".cpp": "C++",
    ".c": "C",
}

EXCLUDED_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    "dist",
    "build",
    ".pytest_cache",
}

MAX_FILES = 2000
MAX_FILE_SIZE = 1_000_000  # 1 MB
from src.quality.rules import analyze_python_file


def scan_repository(repository_path: str) -> dict:
    path = Path(repository_path).expanduser().resolve()

    if not path.exists() or not path.is_dir():
        raise ValueError("The supplied path is not a valid directory.")

    result = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )

    if result.returncode != 0:
        raise ValueError("The selected directory is not a Git repository.")

    repo_root = Path(result.stdout.strip()).resolve()

    files = []
    language_counts = {}
    truncated = False

    for current_root, directories, filenames in os.walk(
        repo_root, followlinks=False
    ):
        directories[:] = sorted(
            directory
            for directory in directories
            if directory not in EXCLUDED_DIRS
            and not (Path(current_root) / directory).is_symlink()
        )

        for filename in sorted(filenames):
            file_path = Path(current_root) / filename

            if file_path.is_symlink():
                continue

            language = SUPPORTED_FILES.get(file_path.suffix.lower())

            if language is None:
                continue

            try:
                size = file_path.stat().st_size
            except OSError:
                continue

            if size > MAX_FILE_SIZE:
                continue

            # Detect an additional eligible file beyond the limit.
            if len(files) >= MAX_FILES:
                truncated = True
                break

            relative_path = file_path.relative_to(repo_root).as_posix()

            files.append({
                "path": relative_path,
                "language": language,
                "size_bytes": size,
            })

            language_counts[language] = (
                language_counts.get(language, 0) + 1
            )

        if truncated:
            break
    quality_issues = []

    for file_info in files:
        if (
            file_info["language"] == "Python"
            and not file_info["path"].startswith("tests/")
        ):
            absolute_path = repo_root / file_info["path"]
            detected_issues = analyze_python_file(str(absolute_path))

            for issue in detected_issues:
                issue["file"] = file_info["path"]
                quality_issues.append(issue)

    return {
        "repository": repo_root.name,
        "repository_path": str(repo_root),
        "total_files": len(files),
        "language_counts": language_counts,
        "files": files,
        "quality_issues": prioritize_issues(quality_issues),
        "truncated": truncated,
        "read_only": True,
    }