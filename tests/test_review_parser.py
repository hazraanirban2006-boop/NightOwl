
from src.agents.review_parser import parse_review_output


def test_parses_valid_structured_review():
    output = """
    Review completed.

    ```json
    {
        "summary": "Implementation looks correct.",
        "files_reviewed": ["src/quality/prioritizer.py"],
        "findings": ["Unknown severity defaults to low."],
        "recommendations": ["Add an edge-case test."]
    }
    ```
    """

    result = parse_review_output(output)

    assert result["structured"] is True
    assert result["review"]["summary"] == "Implementation looks correct."
    assert result["review"]["files_reviewed"] == [
        "src/quality/prioritizer.py"
    ]
    assert result["error"] is None


def test_rejects_missing_json():
    result = parse_review_output("Review completed successfully.")

    assert result["structured"] is False
    assert result["review"] is None


def test_rejects_invalid_json():
    result = parse_review_output("```json\n{invalid}\n```")

    assert result["structured"] is False
    assert result["review"] is None


def test_rejects_missing_fields():
    output = """
    ```json
    {
        "summary": "Looks good."
    }
    ```
    """

    result = parse_review_output(output)

    assert result["structured"] is False
    assert "files_reviewed" in result["error"]


def test_rejects_non_string_findings():
    output = """
    ```json
    {
        "summary": "Review.",
        "files_reviewed": [],
        "findings": [123],
        "recommendations": []
    }
    ```
    """

    result = parse_review_output(output)

    assert result["structured"] is False
    assert "findings" in result["error"]
def test_parses_raw_json_without_fences():
    output = """
    {
        "summary": "Review completed.",
        "files_reviewed": ["src/quality/prioritizer.py"],
        "findings": ["Unknown severity defaults to low."],
        "recommendations": ["Add an edge-case test."]
    }
    omega-agents: completed
    """

    result = parse_review_output(output)

    assert result["structured"] is True
    assert result["review"]["summary"] == "Review completed."
    assert result["error"] is None