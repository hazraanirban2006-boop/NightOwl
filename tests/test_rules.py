from src.quality.rules import analyze_python_file


def create_python_file(tmp_path, content):
    file_path = tmp_path / "sample.py"
    file_path.write_text(content, encoding="utf-8")
    return file_path


def test_detects_long_function(tmp_path):
    body = "\n".join(f"    value_{i} = {i}" for i in range(50))
    file_path = create_python_file(
        tmp_path,
        "def long_function():\n" + body + "\n",
    )

    issues = analyze_python_file(str(file_path))

    assert any(issue["rule_id"] == "NW001" for issue in issues)


def test_does_not_flag_short_function(tmp_path):
    file_path = create_python_file(
        tmp_path,
        "def short_function():\n    return 42\n",
    )

    issues = analyze_python_file(str(file_path))

    assert not any(issue["rule_id"] == "NW001" for issue in issues)


def test_detects_long_file(tmp_path):
    content = "\n".join("# sample line" for _ in range(501))
    file_path = create_python_file(tmp_path, content)

    issues = analyze_python_file(str(file_path))

    assert any(issue["rule_id"] == "NW002" for issue in issues)


def test_detects_todo_and_fixme(tmp_path):
    file_path = create_python_file(
        tmp_path,
        "# TODO: complete this feature\n"
        "# FIXME: handle this bug\n",
    )

    issues = analyze_python_file(str(file_path))

    assert len([issue for issue in issues if issue["rule_id"] == "NW003"]) == 2


def test_detects_syntax_error(tmp_path):
    file_path = create_python_file(
        tmp_path,
        "def broken_function(\n    return 42\n",
    )

    issues = analyze_python_file(str(file_path))

    assert len(issues) == 1
    assert issues[0]["rule_id"] == "NW000"
    assert issues[0]["severity"] == "high"


def test_handles_missing_file(tmp_path):
    file_path = tmp_path / "missing.py"

    issues = analyze_python_file(str(file_path))

    assert issues == []


def test_detects_empty_input_division_in_average_pattern(tmp_path):
    file_path = create_python_file(
        tmp_path,
        "def average(values):\n"
        "    return sum(values) / len(values)\n",
    )

    issues = analyze_python_file(str(file_path))

    issue = next(issue for issue in issues if issue["rule_id"] == "NW004")
    assert issue["line"] == 2
    assert "empty 'values'" in issue["message"]
    assert "ZeroDivisionError" in issue["message"]


def test_does_not_flag_average_with_early_empty_input_guard(tmp_path):
    file_path = create_python_file(
        tmp_path,
        "def average(values):\n"
        "    if not values:\n"
        "        raise ValueError('values must not be empty')\n"
        "    return sum(values) / len(values)\n",
    )

    issues = analyze_python_file(str(file_path))

    assert not any(issue["rule_id"] == "NW004" for issue in issues)
