
import ast
from pathlib import Path


MAX_FUNCTION_LINES = 50
MAX_FILE_LINES = 500


def detect_syntax_error(source: str, file_path: str) -> dict | None:
    """Detect Python syntax errors."""

    try:
        ast.parse(source, filename=file_path)
    except SyntaxError as error:
        return {
            "rule_id": "NW000",
            "type": "syntax_error",
            "severity": "high",
            "message": "Python file contains a syntax error.",
            "line": error.lineno or 1,
        }

    return None


def detect_long_functions(source: str, file_path: str) -> list[dict]:
    """Detect functions exceeding the configured line limit."""

    tree = ast.parse(source, filename=file_path)
    issues = []

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            start_line = node.lineno
            end_line = getattr(node, "end_lineno", start_line)
            function_length = end_line - start_line + 1

            if function_length > MAX_FUNCTION_LINES:
                issues.append({
                    "rule_id": "NW001",
                    "type": "maintainability",
                    "severity": "medium",
                    "message": (
                        f"Function '{node.name}' is too long "
                        f"({function_length} lines)."
                    ),
                    "line": start_line,
                })

    return issues


def detect_long_file(lines: list[str]) -> list[dict]:
    """Detect source files exceeding the configured line limit."""

    if len(lines) <= MAX_FILE_LINES:
        return []

    return [{
        "rule_id": "NW002",
        "type": "maintainability",
        "severity": "medium",
        "message": (
            f"File contains {len(lines)} lines; "
            f"limit is {MAX_FILE_LINES}."
        ),
        "line": 1,
    }]


def detect_work_markers(lines: list[str]) -> list[dict]:
    """Detect unfinished-work markers in Python comment lines."""

    issues = []

    for line_number, line in enumerate(lines, start=1):
        stripped_line = line.strip()

        if not stripped_line.startswith("#"):
            continue

        marker = next(
            (
                item
                for item in ("FIXME", "TODO")
                if item in stripped_line
            ),
            None,
        )

        if marker:
            issues.append({
                "rule_id": "NW003",
                "type": "code_smell",
                "severity": "low",
                "message": f"{marker} marker found in source code.",
                "line": line_number,
            })

    return issues


def analyze_python_file(file_path: str) -> list[dict]:
    """Analyze a Python file and return detected quality issues."""

    path = Path(file_path)

    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return []

    syntax_issue = detect_syntax_error(source, str(path))

    if syntax_issue:
        return [syntax_issue]

    lines = source.splitlines()

    issues = detect_long_functions(source, str(path))
    issues.extend(detect_long_file(lines))
    issues.extend(detect_work_markers(lines))

    return issues
