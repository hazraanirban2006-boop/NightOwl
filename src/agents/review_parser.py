
import json
import re


REVIEW_FIELDS = {
    "summary": str,
    "files_reviewed": list,
    "findings": list,
    "recommendations": list,
}


def validate_review(review: object) -> dict:
    """Validate the structure and types of an Omega review."""

    if not isinstance(review, dict):
        return {
            "structured": False,
            "review": None,
            "error": "Review must be a JSON object.",
        }

    for field, expected_type in REVIEW_FIELDS.items():
        if field not in review or not isinstance(
            review[field], expected_type
        ):
            return {
                "structured": False,
                "review": None,
                "error": f"Missing or invalid field: {field}",
            }

    for field in ("files_reviewed", "findings", "recommendations"):
        if not all(isinstance(item, str) for item in review[field]):
            return {
                "structured": False,
                "review": None,
                "error": f"All items in {field} must be strings.",
            }

    return {
        "structured": True,
        "review": review,
        "error": None,
    }


def parse_review_output(output: str) -> dict:
    """Extract and validate fenced or raw JSON from Omega output."""

    fenced_match = re.search(
        r"```(?:json)?\s*(.*?)\s*```",
        output,
        re.IGNORECASE | re.DOTALL,
    )

    candidates = []

    if fenced_match:
        candidates.append(fenced_match.group(1))

    candidates.append(output)

    last_validation_error = None

    for candidate in candidates:
        decoder = json.JSONDecoder()

        for index, character in enumerate(candidate):
            if character != "{":
                continue

            try:
                review, _ = decoder.raw_decode(candidate[index:])
            except json.JSONDecodeError:
                continue

            result = validate_review(review)

            if result["structured"]:
                return result

            last_validation_error = result["error"]

    return {
        "structured": False,
        "review": None,
        "error": (
            last_validation_error
            or "No valid structured JSON review was found."
        ),
    }
