"""Create the perfradar-demo git repository with a scripted history (plan §6.4).

~45 commits: ordinary changes plus three deliberate performance regressions in different
benchmarks. The culprit commits are written to ``ground_truth.json``.

Usage: python demo/make_history.py [--out demo/workdir/perfradar-demo]
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
TEMPLATE = HERE / "template"
T0 = datetime(2026, 10, 1, 9, 0, tzinfo=UTC)
AUTHORS = [
    ("Olena Koval", "olena@example.org"),
    ("Taras Melnyk", "taras@example.org"),
    ("Iryna Bondar", "iryna@example.org"),
    ("Petro Hnatyk", "petro@example.org"),
]


def git(repo: Path, *args: str, env: dict | None = None) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True, env=env
    ).stdout.strip()


def edit(repo: Path, rel: str, old: str, new: str) -> None:
    p = repo / rel
    s = p.read_text()
    if old not in s:
        raise RuntimeError(f"{rel}: pattern not found: {old!r}")
    p.write_text(s.replace(old, new, 1))


def append(repo: Path, rel: str, text: str) -> None:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a") as f:
        f.write(text)


# ----------------------------------------------------------------------------- steps
# Each step: (message, function(repo)), optionally marked as a regression of a benchmark.


def s_readme(r):
    (r / "README.md").write_text("# textkit\n\nTiny text-processing helpers.\n")


def s_changelog(n):
    return lambda r: append(r, "CHANGELOG.md", f"- maintenance update {n}\n")


def s_docs(n):
    return lambda r: append(r, "docs/usage.md", f"\n## Section {n}\n\nUsage notes, part {n}.\n")


def s_test(n):
    def f(r):
        append(
            r,
            "tests/test_basic.py",
            ("from textkit import dedupe, tokenize\n\n" if n == 0 else "")
            + f"\n\ndef test_case_{n}():\n    assert dedupe(['a', 'a', 'b']) == ['a', 'b']\n"
            f"    assert tokenize('Hi there') == ['hi', 'there']\n",
        )

    return f


def s_stats_helper(r):
    append(
        r,
        "textkit/stats.py",
        "\n\ndef vocabulary_size(tokens: list[str]) -> int:\n    return len(set(tokens))\n",
    )


def s_stats_doc(r):
    edit(r, "textkit/stats.py", '"""Word statistics."""', '"""Word statistics helpers."""')


def s_records_doc(r):
    edit(
        r,
        "textkit/records.py",
        '"""Sort by score (desc), then name."""',
        '"""Sort records by score (descending), then by name."""',
    )


def s_records_validate(r):
    edit(
        r,
        "textkit/records.py",
        '    name, score, city = line.split(",")\n',
        '    name, score, city = line.strip().split(",")\n',
    )


def s_tokenize_doc(r):
    edit(
        r,
        "textkit/tokenize.py",
        '"""Split text into lowercase word tokens."""',
        '"""Split text into lowercase word tokens (ASCII letters, digits, _ \' -)."""',
    )


def s_dedupe_doc(r):
    edit(
        r,
        "textkit/dedupe.py",
        '"""Remove duplicates, keeping the first occurrence."""',
        '"""Remove duplicates while keeping the first occurrence of every item."""',
    )


def s_ci_config(r):
    append(r, "setup.cfg", "[tool:pytest]\ntestpaths = tests benchmarks\n")


def s_cli(r):
    append(
        r,
        "textkit/cli.py",
        '"""Command line entry point."""\n\nimport sys\n\nfrom textkit '
        "import tokenize, top_words\n\n\ndef main() -> None:\n    text = sys.stdin.read()\n"
        "    for w, c in top_words(tokenize(text)):\n        print(w, c)\n",
    )


def s_cli_help(r):
    edit(
        r,
        "textkit/cli.py",
        '"""Command line entry point."""',
        '"""Command line entry point: prints the most frequent words."""',
    )


# --- regressions -------------------------------------------------------------------


def r_tokenize_regex(r):
    # validate every token with a regex compiled inside the loop
    edit(
        r,
        "textkit/tokenize.py",
        "    return [m.group(0).lower() for m in WORD_RE.finditer(text)]\n",
        "    out = []\n"
        "    for m in WORD_RE.finditer(text):\n"
        "        tok = m.group(0).lower()\n"
        '        if re.compile(r"^[a-z0-9_\'-]+$").match(tok):\n'
        "            out.append(tok)\n"
        "    return out\n",
    )


def r_dedupe_quadratic(r):
    # "simplify" dedupe: list membership -> O(n^2)
    edit(
        r,
        "textkit/dedupe.py",
        "    seen: set[str] = set()\n    out: list[str] = []\n    for x in items:\n"
        "        if x not in seen:\n            seen.add(x)\n            out.append(x)\n",
        "    out: list[str] = []\n    for x in items:\n        if x not in out:\n"
        "            out.append(x)\n",
    )


def r_records_copy(r):
    # defensive copy of every record before sorting
    edit(
        r,
        "textkit/records.py",
        '    return sorted(records, key=lambda r: (-r["score"], r["name"]))\n',
        "    copied = []\n    for rec in records:\n        copied.append(dict(rec))\n"
        "        copied = list(copied) if len(copied) % 64 == 0 else copied\n"
        '    return sorted(copied, key=lambda r: (-r["score"], r["name"]))\n',
    )


STEPS: list[tuple[str, object, str | None]] = [
    ("Add README", s_readme, None),
    ("Add changelog", s_changelog(1), None),
    ("docs: usage section 1", s_docs(1), None),
    ("tests: basic tests", s_test(0), None),
    ("stats: add vocabulary_size", s_stats_helper, None),
    ("docs: usage section 2", s_docs(2), None),
    ("tests: more cases", s_test(1), None),
    ("records: strip input lines", s_records_validate, None),
    ("chore: pytest config", s_ci_config, None),
    ("docs: usage section 3", s_docs(3), None),
    ("Add CLI entry point", s_cli, None),
    ("changelog update", s_changelog(2), None),
    ("tests: dedupe/tokenize case 2", s_test(2), None),
    ("stats: docstring", s_stats_doc, None),
    ("docs: usage section 4", s_docs(4), None),
    ("cli: describe output", s_cli_help, None),
    ("changelog update", s_changelog(3), None),
    ("tests: case 3", s_test(3), None),
    ("docs: usage section 5", s_docs(5), None),
    ("records: docstring", s_records_doc, None),
    ("changelog update", s_changelog(4), None),
    ("tests: case 4", s_test(4), None),
    ("tokenize: clarify docstring", s_tokenize_doc, None),
    ("tokenize: validate tokens against the allowed alphabet", r_tokenize_regex, "test_tokenize"),
    ("docs: usage section 6", s_docs(6), None),
    ("changelog update", s_changelog(5), None),
    ("tests: case 5", s_test(5), None),
    ("docs: usage section 7", s_docs(7), None),
    ("dedupe: docstring", s_dedupe_doc, None),
    ("tests: case 6", s_test(6), None),
    ("changelog update", s_changelog(6), None),
    ("dedupe: simplify implementation, drop helper set", r_dedupe_quadratic, "test_dedupe"),
    ("docs: usage section 8", s_docs(8), None),
    ("tests: case 7", s_test(7), None),
    ("changelog update", s_changelog(7), None),
    ("docs: usage section 9", s_docs(9), None),
    ("tests: case 8", s_test(8), None),
    ("changelog update", s_changelog(8), None),
    ("records: defensive copy of input records", r_records_copy, "test_sort_records"),
    ("docs: usage section 10", s_docs(10), None),
    ("tests: case 9", s_test(9), None),
    ("changelog update", s_changelog(9), None),
    ("docs: usage section 11", s_docs(11), None),
    ("tests: case 10", s_test(10), None),
    ("changelog update", s_changelog(10), None),
]


def build(out: Path) -> dict:
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    git(out, "init", "-q", "-b", "main")
    shutil.copytree(TEMPLATE, out, dirs_exist_ok=True)
    for p in out.rglob("__pycache__"):
        shutil.rmtree(p)
    truth = {"repo": str(out), "culprits": []}
    commits = [("Initial import of textkit", None, None)] + STEPS
    for i, (msg, fn, bench) in enumerate(commits):
        if fn is not None:
            fn(out)
        name, email = AUTHORS[i % len(AUTHORS)]
        ts = (T0 + timedelta(hours=6 * i)).isoformat()
        env = {
            **os.environ,
            "GIT_AUTHOR_NAME": name,
            "GIT_AUTHOR_EMAIL": email,
            "GIT_COMMITTER_NAME": name,
            "GIT_COMMITTER_EMAIL": email,
            "GIT_AUTHOR_DATE": ts,
            "GIT_COMMITTER_DATE": ts,
        }
        git(out, "add", "-A")
        git(out, "commit", "-q", "-m", msg, env=env)
        if bench:
            truth["culprits"].append(
                {
                    "hash": git(out, "rev-parse", "HEAD"),
                    "index": i,
                    "benchmark": bench,
                    "message": msg,
                }
            )
    truth["n_commits"] = len(commits)
    (out.parent / "ground_truth.json").write_text(json.dumps(truth, indent=1))
    return truth


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=HERE / "workdir" / "perfradar-demo")
    a = ap.parse_args()
    t = build(a.out)
    print(f"{t['n_commits']} commits -> {a.out}")
    for c in t["culprits"]:
        print(f"  culprit #{c['index']}: {c['hash'][:10]} {c['benchmark']}: {c['message']}")


if __name__ == "__main__":
    main()
