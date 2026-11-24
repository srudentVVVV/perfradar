"""Order-preserving de-duplication."""


def dedupe(items: list[str]) -> list[str]:
    """Remove duplicates, keeping the first occurrence."""
    seen: set[str] = set()
    out: list[str] = []
    for x in items:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out
