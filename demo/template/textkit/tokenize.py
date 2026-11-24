"""Tokenizer for plain text."""

import re

WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9_'-]*")


def tokenize(text: str) -> list[str]:
    """Split text into lowercase word tokens."""
    return [m.group(0).lower() for m in WORD_RE.finditer(text)]
