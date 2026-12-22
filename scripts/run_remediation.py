"""Run one bounded, single-finding remediation attempt and print JSON evidence."""

import argparse
import json
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Attempt exactly one bounded remediation for a supported "
            "deterministic finding in an isolated Git worktree."
        )
    )
    parser.add_argument(
        "--repository",
        default=".",
        help="Path to the Git repository to remediate (default: current directory).",
    )
    parser.add_argument(
        "--rule-id",
        default="NW001",
        help="Supported deterministic rule to remediate (only NW001 is supported).",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Optional path to write the JSON evidence report.",
    )
    args = parser.parse_args(argv)

    repository_root = Path(__file__).resolve().parents[1]
    if str(repository_root) not in sys.path:
        sys.path.insert(0, str(repository_root))
    from src.remediation.workflow import run_bounded_remediation

    result = run_bounded_remediation(args.repository, args.rule_id)
    rendered = json.dumps(result, indent=2, ensure_ascii=False)
    if args.output:
        output_path = Path(args.output).expanduser().resolve()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0 if result.get("accepted") is True else 1


if __name__ == "__main__":
    sys.exit(main())
