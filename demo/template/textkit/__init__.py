"""textkit — a tiny text-processing library used to demonstrate PerfRadar in CI."""

from textkit.dedupe import dedupe
from textkit.records import parse_line, sort_records
from textkit.stats import top_words
from textkit.tokenize import tokenize

__all__ = ["dedupe", "parse_line", "sort_records", "tokenize", "top_words"]
