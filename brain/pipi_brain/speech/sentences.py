"""Cut a live reply into sentences, so the first one can be synthesized and spoken early.

Pure and deterministic (used by ``phases/voice.py``). A sentence ends at ``.``, ``!`` or ``?``
(closing quotes/brackets stay with it) when the next word does not start with a lowercase
letter. Abbreviations ("e.g.", "Mr.") and decimals ("3.14") never end a sentence. Fragments
shorter than ``MIN_WORDS`` words ("Oh!", "Nice work!") join their neighbour, so Pipi never
says a one-word line followed by a tiny pause.
"""

from __future__ import annotations

import re

MIN_WORDS = 3
ABBREVIATIONS = frozenset(
    {"e.g.", "i.e.", "mr.", "mrs.", "ms.", "dr.", "prof.", "st.", "vs.", "etc.", "a.m.", "p.m."}
)
_SENTENCE_END = re.compile(r"[.!?]+[\"'”’)\]]*$")
_LEADING_PUNCT = re.compile(r"^[\"'“‘(\[]+")


def split_sentences(text: str) -> list[str]:
    """``text`` as a list of speakable sentences (empty list for blank text)."""
    words = text.split()
    pieces: list[str] = []
    current: list[str] = []
    for index, word in enumerate(words):
        current.append(word)
        following = words[index + 1] if index + 1 < len(words) else None
        if following is not None and _ends_sentence(word, following):
            pieces.append(" ".join(current))
            current = []
    if current:
        pieces.append(" ".join(current))
    return _merge_tiny(pieces)


def _ends_sentence(word: str, following: str) -> bool:
    if not _SENTENCE_END.search(word) or word.lower() in ABBREVIATIONS:
        return False
    first = _LEADING_PUNCT.sub("", following)[:1]
    return not first.islower()


def _merge_tiny(pieces: list[str]) -> list[str]:
    merged: list[str] = []
    for piece in pieces:
        if merged and _word_count(merged[-1]) < MIN_WORDS:
            merged[-1] = f"{merged[-1]} {piece}"
        else:
            merged.append(piece)
    if len(merged) > 1 and _word_count(merged[-1]) < MIN_WORDS:
        merged[-2:] = [f"{merged[-2]} {merged[-1]}"]
    return merged


def _word_count(text: str) -> int:
    return len(text.split())
