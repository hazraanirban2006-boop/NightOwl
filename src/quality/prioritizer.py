PRIORITY_CONFIG = {
    "high": {
        "priority": "critical",
        "score": 100,
    },
    "medium": {
        "priority": "high",
        "score": 70,
    },
    "low": {
        "priority": "low",
        "score": 30,
    },
}


def prioritize_issues(issues: list[dict]) -> list[dict]:
    """Assign priority labels and scores, then rank issues."""

    prioritized = []

    for issue in issues:
        severity = issue.get("severity", "low").lower()

        config = PRIORITY_CONFIG.get(
            severity,
            PRIORITY_CONFIG["low"],
        )

        prioritized_issue = {
            **issue,
            "priority": config["priority"],
            "priority_score": config["score"],
        }

        prioritized.append(prioritized_issue)

    return sorted(
        prioritized,
        key=lambda issue: issue["priority_score"],
        reverse=True,
    )