
import json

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



def extract_fenced_json(output: str) -> str | None:
    """Extract JSON from a fenced code block without regex."""

    start = output.find("```")

    while start != -1:
        content_start = start + 3
        end = output.find("```", content_start)

        if end == -1:
            break

        block = output[content_start:end].strip()

        if block[:4].lower() == "json" and (
            len(block) == 4 or block[4].isspace()
        ):
            block = block[4:].strip()

        if block.startswith("{"):
            return block

        start = output.find("```", end + 3)

    return None


def parse_review_output(output: str) -> dict:
    """Extract and validate fenced or raw JSON from Omega output."""

    candidates = [output]
    fenced_json = extract_fenced_json(output)

    if fenced_json:
        candidates.insert(0, fenced_json)

    decoder = json.JSONDecoder()
    last_validation_error = None

    for candidate in candidates:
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
