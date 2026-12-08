"""Shows the results of pytest in GitHub's job summary. Fails if any test was skipped.

Usage: python scripts/ci_test_report.py FOLDER, with junit.xml and coverage.xml in the folder
"""

import os
import sys
from pathlib import Path
from xml.etree import ElementTree


def main(folder: Path) -> str | None:
    """Return what's wrong, or None."""
    try:
        cases = list(ElementTree.parse(folder / "junit.xml").iter("testcase"))
    except (OSError, ElementTree.ParseError) as exc:
        return f"No test results: {exc}"

    skipped = [case for case in cases if case.find("skipped") is not None]
    failed = [
        case
        for case in cases
        if case.find("failure") is not None or case.find("error") is not None
    ]
    lines = [
        "## Backend tests",
        "",
        "| Tests | Failed | Skipped | Coverage |",
        "| --- | --- | --- | --- |",
        f"| {len(cases)} | {len(failed)} | {len(skipped)} | {read_coverage(folder)} |",
        "",
    ]
    for title, group in (("Failed", failed), ("Skipped", skipped)):
        lines += [f"- {title}: `{get_name(case)}`" for case in group]
    show("\n".join(lines) + "\n")

    if not cases:
        return "No tests were run"
    if skipped:
        names = "\n".join(f"  {get_name(case)}" for case in skipped)
        return f"Tests were skipped, but CI has to run all of them:\n{names}"
    return None


def read_coverage(folder: Path) -> str:
    try:
        root = ElementTree.parse(folder / "coverage.xml").getroot()
    except (OSError, ElementTree.ParseError):
        return "unknown"
    return f"{float(root.get('line-rate', 0)):.1%}"


def get_name(case: ElementTree.Element) -> str:
    return f"{case.get('classname')}::{case.get('name')}"


def show(text: str) -> None:
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as file:
            file.write(text)


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
