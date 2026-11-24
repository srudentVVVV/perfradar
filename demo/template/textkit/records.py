"""Sorting of parsed records."""


def parse_line(line: str) -> dict:
    name, score, city = line.split(",")
    return {"name": name, "score": int(score), "city": city}


def sort_records(records: list[dict]) -> list[dict]:
    """Sort by score (desc), then name."""
    return sorted(records, key=lambda r: (-r["score"], r["name"]))
