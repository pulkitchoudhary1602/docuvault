"""Turns Tesseract's list of words into text, without those that are probably wrong."""

import re
from dataclasses import dataclass, field
from itertools import groupby
from typing import Any

# If a page has too little text to be acceptable, it's still used with this many words, or with
# fewer if Tesseract is very sure.
MIN_WORDS = 3
SURE = 80
# If Tesseract is less sure than this, the page may be sideways.
CONFIDENT = 60
# Single letters in a row: more likely specks of dirt, unless Tesseract is sure
MAX_SINGLE_LETTERS = 2
SINGLE_LETTER_CONFIDENCE = 70


@dataclass
class Word:
    text: str
    confidence: float  # 0 to 100
    line: tuple[int, int, int]  # numbers of the block, paragraph and line


@dataclass
class Result:
    words: list[Word] = field(default_factory=list)
    confidence: float = 0  # average, including the words that were dropped

    @property
    def text(self) -> str:
        paragraphs = []
        for _, paragraph in groupby(self.words, key=lambda word: word.line[:2]):
            lines = groupby(paragraph, key=lambda word: word.line)
            paragraphs.append(
                "\n".join(" ".join(word.text for word in line) for _, line in lines)
            )
        return "\n\n".join(paragraphs)

    @property
    def score(self) -> float:
        return sum(len(word.text) * word.confidence for word in self.words)

    @property
    def is_confident(self) -> bool:
        return self.confidence >= CONFIDENT

    @property
    def is_usable(self) -> bool:
        return len(self.words) >= MIN_WORDS or any(
            word.confidence >= SURE and len(word.text) >= 3 for word in self.words
        )


def read(data: dict[str, list[Any]], min_confidence: float) -> Result:
    """data is from pytesseract.image_to_data()."""
    found = find_words(data)
    if not found:
        return Result()
    average = sum(word.confidence for word in found) / len(found)
    words = [
        word
        for word in found
        if word.confidence >= min_confidence and not is_garbage(word.text)
    ]
    return Result(remove_single_letters(words), average)


def find_words(data: dict[str, list[Any]]) -> list[Word]:
    words = []
    columns = ("text", "conf", "block_num", "par_num", "line_num")
    for text, confidence, *line in zip(*(data.get(name, []) for name in columns)):
        text = str(text).strip()
        # Rows for blocks and lines have no text, and -1.
        if text and float(confidence) >= 0:
            words.append(Word(text, float(confidence), tuple(line)))
    return words


def is_garbage(text: str) -> bool:
    if not any(char.isalnum() for char in text):
        return True
    # The same letter again and again, like "eeee" or "lllll"
    return re.fullmatch(r"([^\W\d_])\1{3,}", text, re.IGNORECASE) is not None


def remove_single_letters(words: list[Word]) -> list[Word]:
    result: list[Word] = []
    for (_, is_single), group in groupby(
        words, key=lambda word: (word.line, len(word.text) == 1 and word.text.isalpha())
    ):
        run = list(group)
        average = sum(word.confidence for word in run) / len(run)
        if (
            is_single
            and len(run) > MAX_SINGLE_LETTERS
            and average < SINGLE_LETTER_CONFIDENCE
        ):
            continue
        result += run
    return result
