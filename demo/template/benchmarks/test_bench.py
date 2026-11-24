"""pytest-benchmark suite of textkit (one benchmark = one PerfRadar series)."""

import random

from textkit import dedupe, parse_line, sort_records, tokenize, top_words

random.seed(1)
WORDS = [f"w{random.randint(0, 400)}" for _ in range(3000)]
TEXT = " ".join(WORDS[:1500]) + " Hello, world! It's a test-case."
LINES = [f"user{i},{random.randint(0, 1000)},city{i % 17}" for i in range(1500)]
RECORDS = [parse_line(x) for x in LINES]
TOKENS = tokenize(TEXT)


def test_tokenize(benchmark):
    benchmark(tokenize, TEXT)


def test_dedupe(benchmark):
    benchmark(dedupe, WORDS)


def test_sort_records(benchmark):
    benchmark(sort_records, RECORDS)


def test_top_words(benchmark):
    benchmark(top_words, TOKENS, 20)
