"""The rules for finding documents by their filename."""

import html
import re
from dataclasses import dataclass, field

# A "quoted phrase" (the closing quote may be missing) or a word, maybe after a minus
TOKEN = re.compile(r'(?P<minus>-?)(?:"(?P<phrase>[^"]*)"?|(?P<word>[^\s"]+))')


@dataclass
class NameQuery:
    """The filename must contain all the positive tokens and none of the negative ones."""

    positive: list[str] = field(default_factory=list)
    negative: list[str] = field(default_factory=list)


def parse_name_query(q: str) -> NameQuery:
    query = NameQuery()
    for match in TOKEN.finditer(q.lower()):
        phrase, word = match["phrase"], match["word"]
        if word == "or" and not match["minus"]:
            continue  # the search operator
        # Like the search cache, treat several spaces as one.
        token = " ".join((word if phrase is None else phrase).split())
        # A minus alone is taken as a word.
        if not token or (token == "-" and not match["minus"]):
            continue
        tokens = query.negative if match["minus"] else query.positive
        if token not in tokens:
            tokens.append(token)
    return query


def escape_like(text: str) -> str:
    """Make LIKE take the text literally. For use with ESCAPE '\\'."""
    return re.sub(r"([\\%_])", r"\\\1", text)


def highlight_filename(filename: str, tokens: list[str]) -> str:
    """Return the filename as safe HTML, with <mark> around the tokens."""
    # First find the highlighted characters, because tokens may overlap.
    highlighted = [False] * len(filename)
    for token in tokens:
        # (?=...) also finds occurrences that overlap each other.
        pattern = re.compile(f"(?=({re.escape(token)}))", re.IGNORECASE)
        for match in pattern.finditer(filename):
            start, end = match.span(1)
            highlighted[start:end] = [True] * (end - start)

    # Then escape each part by itself, so that tokens can't match inside "&lt;".
    parts = []
    start = 0
    for end in range(1, len(filename) + 1):
        if end == len(filename) or highlighted[end] != highlighted[start]:
            part = html.escape(filename[start:end])
            parts.append(f"<mark>{part}</mark>" if highlighted[start] else part)
            start = end
    return "".join(parts)
