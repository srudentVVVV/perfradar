"""Word statistics."""

from collections import Counter


def top_words(tokens: list[str], n: int = 10) -> list[tuple[str, int]]:
    return Counter(tokens).most_common(n)
