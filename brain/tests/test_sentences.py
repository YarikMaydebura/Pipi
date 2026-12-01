"""split_sentences: a live reply cut into sentences so the first one can be spoken early."""

from __future__ import annotations

import pytest

from pipi_brain.speech.sentences import split_sentences


@pytest.mark.parametrize(
    ("text", "parts"),
    [
        (
            "Nice to meet you, Lena! What do you do for fun?",
            ["Nice to meet you, Lena!", "What do you do for fun?"],
        ),
        (
            "That sounds great. I love that game too. Which level is your favourite?",
            ["That sounds great.", "I love that game too.", "Which level is your favourite?"],
        ),
        ("Just one sentence here.", ["Just one sentence here."]),
        ("No final punctuation at all", ["No final punctuation at all"]),
    ],
)
def test_splits_at_sentence_ends(text: str, parts: list[str]) -> None:
    assert split_sentences(text) == parts


@pytest.mark.parametrize(
    "text",
    [
        "Lucid means clear, e.g. a lucid explanation is easy to follow.",
        "It is like Mr. Bean trying to read in the dark.",
        "Pi is about 3.14 and that is plenty for most things.",
        "We meet at 3 p.m. tomorrow to talk it through.",
        "Apples vs. oranges is a classic comparison, right?",
    ],
)
def test_does_not_split_abbreviations_or_decimals(text: str) -> None:
    assert split_sentences(text) == [text]


def test_tiny_fragments_join_the_next_sentence() -> None:
    assert split_sentences("Oh! That is a cool game. What do you like about it?") == [
        "Oh! That is a cool game.",
        "What do you like about it?",
    ]


def test_a_tiny_last_fragment_joins_the_previous_sentence() -> None:
    assert split_sentences("You did really well on that one. Nice work!") == [
        "You did really well on that one. Nice work!"
    ]


def test_closing_quotes_stay_with_their_sentence() -> None:
    assert split_sentences('You said "I love Elden Ring!" That is so cool. Tell me more?') == [
        'You said "I love Elden Ring!"',
        "That is so cool.",
        "Tell me more?",
    ]


def test_lowercase_after_a_dot_is_not_a_new_sentence() -> None:
    text = "The word is from Greek, roughly. it means bright and clear."
    assert split_sentences(text) == [text]


def test_whitespace_is_normalised_and_empty_text_gives_nothing() -> None:
    assert split_sentences("  Hello   there friend!\n  How are you today? ") == [
        "Hello there friend!",
        "How are you today?",
    ]
    assert split_sentences("   ") == []
