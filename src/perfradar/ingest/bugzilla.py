"""Bugzilla REST client (plan §6.3): ``regressed_by`` gives the bug that caused a regression."""

from __future__ import annotations

from perfradar.ingest.http import CachedClient

BZ = "https://bugzilla.mozilla.org/rest"
FIELDS = "id,regressed_by,product,component,summary,creation_time"


class Bugzilla:
    def __init__(self, client: CachedClient) -> None:
        self.c = client

    def bug(self, bug_id: int) -> dict | None:
        j = self.c.get_json(f"{BZ}/bug/{int(bug_id)}?include_fields={FIELDS}")
        bugs = (j or {}).get("bugs") or []
        return bugs[0] if bugs else None

    def regressed_by(self, bug_id: int) -> list[int]:
        b = self.bug(bug_id)
        return [int(x) for x in (b or {}).get("regressed_by") or []]
