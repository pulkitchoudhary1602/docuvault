import pytest

from app.services.name_matching import (
    escape_like,
    highlight_filename,
    parse_name_query,
)


@pytest.mark.parametrize(
    ("q", "positive", "negative"),
    [
        ("Annual  REPORT", ["annual", "report"], []),
        ('"Annual  report" 2026', ["annual report", "2026"], []),
        ('"annual report', ["annual report"], []),
        ('a"b c"d', ["a", "b c", "d"], []),
        ("apple OR pear or plum", ["apple", "pear", "plum"], []),
        ('"or"', ["or"], []),
        ("order", ["order"], []),
        ("apple -draft", ["apple"], ["draft"]),
        ('apple -"old draft"', ["apple"], ["old draft"]),
        ("-draft", [], ["draft"]),
        ("sem-marksheet", ["sem-marksheet"], []),
        ("apple - pear", ["apple", "pear"], []),
        ("apple apple", ["apple"], []),
        ('"" " " -""', [], []),
        ("", [], []),
    ],
)
def test_parse(q, positive, negative):
    query = parse_name_query(q)

    assert (query.positive, query.negative) == (positive, negative)


def test_escape_like():
    assert escape_like(r"100%_a\b") == r"100\%\_a\\b"


@pytest.mark.parametrize(
    ("filename", "tokens", "expected"),
    [
        ("a.txt", [], "a.txt"),
        ("Report.pdf", ["report"], "<mark>Report</mark>.pdf"),
        ("a-b-a", ["a"], "<mark>a</mark>-b-<mark>a</mark>"),
        ("report.pdf", ["pdf", "rep"], "<mark>rep</mark>ort.<mark>pdf</mark>"),
        ("abcd", ["abc", "bcd"], "<mark>abcd</mark>"),
        ("banana", ["ana"], "b<mark>anana</mark>"),
        ("a.b", ["."], "a<mark>.</mark>b"),
        ("<b>x</b>.txt", ["b"], "&lt;<mark>b</mark>&gt;x&lt;/<mark>b</mark>&gt;.txt"),
        ("<b>x</b>.txt", ["<b>"], "<mark>&lt;b&gt;</mark>x&lt;/b&gt;.txt"),
        ("a&b.txt", ["amp"], "a&amp;b.txt"),
        ("a&lt;.txt", ["lt"], "a&amp;<mark>lt</mark>;.txt"),
        ("<mark>.txt", ["mark"], "&lt;<mark>mark</mark>&gt;.txt"),
        ("", ["a"], ""),
    ],
)
def test_highlight(filename, tokens, expected):
    assert highlight_filename(filename, tokens) == expected
