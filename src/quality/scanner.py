
import os
import subprocess
from pathlib import Path

from src.quality.prioritizer import prioritize_issues
from src.quality.rules import analyze_python_file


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


def get_repository_root(repository_path: str) -> Path:
    """Validate a directory and return its Git repository root."""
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

    return Path(result.stdout.strip()).resolve()


def is_supported_file(file_path: Path) -> str | None:
    """Return the language for an eligible source file."""
    if file_path.is_symlink():
        return None

    language = SUPPORTED_FILES.get(file_path.suffix.lower())

    if language is None:
        return None

    try:
        if file_path.stat().st_size > MAX_FILE_SIZE:
            return None
    except OSError:
        return None

    return language


def collect_repository_files(
    repo_root: Path,
) -> tuple[list[dict], dict, bool]:
    """Discover supported files while respecting scan limits."""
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
            language = is_supported_file(file_path)

            if language is None:
                continue

            if len(files) >= MAX_FILES:
                truncated = True
                break

            relative_path = file_path.relative_to(repo_root).as_posix()

            files.append({
                "path": relative_path,
                "language": language,
                "size_bytes": file_path.stat().st_size,
            })

            language_counts[language] = (
                language_counts.get(language, 0) + 1
            )

        if truncated:
            break

    return files, language_counts, truncated


def analyze_repository_files(
    repo_root: Path,
    files: list[dict],
) -> list[dict]:
    """Analyze eligible Python files and collect quality issues."""
    quality_issues = []

    for file_info in files:
        relative_path = file_info["path"]

        if (
            file_info["language"] != "Python"
            or relative_path.startswith("tests/")
        ):
            continue

        absolute_path = repo_root / relative_path
        detected_issues = analyze_python_file(str(absolute_path))

        for issue in detected_issues:
            issue["file"] = relative_path
            quality_issues.append(issue)

    return prioritize_issues(quality_issues)


def scan_repository(repository_path: str) -> dict:
    """Scan a Git repository and return its quality findings."""
    repo_root = get_repository_root(repository_path)

    files, language_counts, truncated = collect_repository_files(
        repo_root
    )

    quality_issues = analyze_repository_files(repo_root, files)

    return {
        "repository": repo_root.name,
        "repository_path": str(repo_root),
        "total_files": len(files),
        "language_counts": language_counts,
        "files": files,
        "quality_issues": quality_issues,
        "truncated": truncated,
        "read_only": True,
    }
