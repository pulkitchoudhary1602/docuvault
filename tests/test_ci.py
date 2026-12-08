"""Tests of the helpers for CI."""

import pytest

from scripts.ci_test_report import main
from tests.requirements import skip_or_fail


def test_skipped_on_a_developers_computer(monkeypatch):
    monkeypatch.delenv("CI", raising=False)

    with pytest.raises(pytest.skip.Exception, match="No Postgres"):
        skip_or_fail("No Postgres")


def test_failed_in_ci(monkeypatch):
    monkeypatch.setenv("CI", "true")

    with pytest.raises(pytest.fail.Exception, match="No Postgres"):
        skip_or_fail("No Postgres")


@pytest.mark.parametrize(
    ("cases", "problem"),
    [
        ('<testcase classname="a" name="b"/>', None),
        ('<testcase classname="a" name="b"><failure/></testcase>', None),  # pytest failed
        ('<testcase classname="a" name="b"><skipped/></testcase>', "a::b"),
        ("", "No tests"),
        (None, "No test results"),
    ],
)
def test_report(tmp_path, monkeypatch, cases, problem):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    if cases is not None:
        xml = f"<testsuites><testsuite>{cases}</testsuite></testsuites>"
        (tmp_path / "junit.xml").write_text(xml)
        (tmp_path / "coverage.xml").write_text('<coverage line-rate="0.9123"/>')

    result = main(tmp_path)

    if problem is None:
        assert result is None
    else:
        assert problem in result
    if cases is not None:
        assert "91.2%" in summary.read_text("utf-8")
