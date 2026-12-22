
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


def detect_sum_divided_by_length(tree: ast.AST, file_path: str) -> list[dict]:
    """Flag the direct empty-collection average pattern deterministically.

    This intentionally recognizes only ``sum(name) / len(name)`` in a
    function. It reports a potential runtime defect because an empty input
    makes the divisor zero; it does not attempt broad symbolic reasoning.
    """
    issues = []
    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        guards = []
        for statement in function.body:
            if not isinstance(statement, ast.If):
                continue
            test = statement.test
            if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
                if isinstance(test.operand, ast.Name):
                    if any(isinstance(node, (ast.Return, ast.Raise))
                           for node in statement.body):
                        guards.append((test.operand.id, statement.end_lineno))

        for node in ast.walk(function):
            if not isinstance(node, ast.BinOp) or not isinstance(node.op, ast.Div):
                continue
            numerator, denominator = node.left, node.right
            if not (isinstance(numerator, ast.Call) and isinstance(numerator.func, ast.Name)
                    and numerator.func.id == "sum" and len(numerator.args) == 1
                    and isinstance(numerator.args[0], ast.Name)):
                continue
            if not (isinstance(denominator, ast.Call) and isinstance(denominator.func, ast.Name)
                    and denominator.func.id == "len" and len(denominator.args) == 1
                    and isinstance(denominator.args[0], ast.Name)):
                continue
            name = numerator.args[0].id
            if denominator.args[0].id != name or any(
                guard_name == name and guard_end < node.lineno
                for guard_name, guard_end in guards
            ):
                continue
            issues.append({
                "rule_id": "NW004",
                "type": "correctness",
                "severity": "medium",
                "message": (
                    f"Potential ZeroDivisionError: empty '{name}' input makes "
                    "the sum divided by its length divide by zero."
                ),
                "file": file_path,
                "line": node.lineno,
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

    tree = ast.parse(source, filename=str(path))
    issues = detect_long_functions(source, str(path))
    issues.extend(detect_long_file(lines))
    issues.extend(detect_work_markers(lines))
    issues.extend(detect_sum_divided_by_length(tree, str(path)))

    return issues
