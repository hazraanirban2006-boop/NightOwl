"""Structured Omega remediation decision prompt and strict parser."""

import json

from src.agents.review_parser import extract_fenced_json
from src.agents.tirion_agent import format_source_manifest


DECISION_FIELDS = {
    "applicable": bool,
    "rule_id": str,
    "target_file": str,
    "finding_line": int,
    "summary": str,
    "instructions": str,
}


def build_decision_task(finding: dict, source_manifest: list[dict]) -> str:
    """Ask Omega for one bounded, structured remediation decision."""
    finding_json = json.dumps({
        "rule_id": finding["rule_id"],
        "file": finding["file"],
        "line": finding["line"],
        "severity": finding["severity"],
        "message": finding["message"],
    }, ensure_ascii=False, indent=2)
    instructions = (
        "You are NightOwl's remediation planner. Review exactly one deterministic "
        "finding and the verified inline source supplied below. Do not use tools, "
        "read the workspace, or modify files. Decide whether the finding is "
        "applicable and safe to remediate with one minimal, behavior-preserving "
        "edit to the target production file only. Do not propose editing tests, "
        "configuration, credentials, or unrelated files. For NW001, the goal is "
        "to reduce the reported function to 50 lines or fewer without changing "
        "its function name, signature, logic, guards, or return values. Prefer "
        "the smallest possible structural change. A good option is to consolidate "
        "one existing multi-line boolean condition inside that function onto a "
        "single physical line, which reduces line count while keeping identical "
        "logic; otherwise extract a small module-level helper. Your instructions "
        "must name the exact function, identify the exact condition or block by "
        "its current text, and state the exact replacement code to write so a "
        "small local editor can apply it with confidence. "
        "Return only one fenced JSON block with exactly these fields: "
        "applicable (boolean), rule_id (string), target_file (string), "
        "finding_line (integer), summary (nonempty string), instructions "
        "(nonempty string with concrete edit guidance for Tirion). "
        "Set rule_id, target_file, and finding_line to exactly the finding values. "
        "Do not include prose outside the JSON block.\n\n"
        f"Finding:\n{finding_json}"
    )
    return "\n\n".join([instructions, *format_source_manifest(source_manifest)])


def validate_decision(decision: object, finding: dict) -> dict:
    """Fail closed unless Omega returned the exact supported decision shape."""
    if not isinstance(decision, dict):
        return {"structured": False, "decision": None,
                "error": "Remediation decision must be a JSON object."}
    if set(decision) != set(DECISION_FIELDS):
        missing = sorted(set(DECISION_FIELDS) - set(decision))
        extra = sorted(set(decision) - set(DECISION_FIELDS))
        details = []
        if missing:
            details.append(f"missing: {', '.join(missing)}")
        if extra:
            details.append(f"unsupported: {', '.join(extra)}")
        return {"structured": False, "decision": None,
                "error": "Decision fields mismatch (" + "; ".join(details) + ")."}
    for field, expected_type in DECISION_FIELDS.items():
        value = decision[field]
        if expected_type is int:
            valid = type(value) is int
        else:
            valid = isinstance(value, expected_type)
        if not valid:
            return {"structured": False, "decision": None,
                    "error": f"Decision field {field} has an invalid type."}
    if decision["rule_id"] != finding["rule_id"]:
        return {"structured": False, "decision": None,
                "error": "Decision rule_id does not match the selected finding."}
    if decision["target_file"] != finding["file"]:
        return {"structured": False, "decision": None,
                "error": "Decision target_file does not match the selected finding."}
    if decision["finding_line"] != finding["line"]:
        return {"structured": False, "decision": None,
                "error": "Decision finding_line does not match the selected finding."}
    if not decision["summary"].strip() or not decision["instructions"].strip():
        return {"structured": False, "decision": None,
                "error": "Decision summary and instructions must be nonempty."}
    return {"structured": True, "decision": decision, "error": None}


def parse_decision_output(output: str, finding: dict) -> dict:
    """Extract and validate fenced or raw JSON from Omega output."""
    if not isinstance(output, str):
        output = ""
    candidates = [output]
    fenced = extract_fenced_json(output)
    if fenced:
        candidates.insert(0, fenced)
    decoder = json.JSONDecoder()
    last_error = None
    for candidate in candidates:
        for index, character in enumerate(candidate):
            if character != "{":
                continue
            try:
                decision, _ = decoder.raw_decode(candidate[index:])
            except json.JSONDecodeError:
                continue
            result = validate_decision(decision, finding)
            if result["structured"]:
                return result
            last_error = result["error"]
    return {
        "structured": False,
        "decision": None,
        "error": last_error or "No valid structured remediation decision found.",
    }
