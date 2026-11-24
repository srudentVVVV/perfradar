"""HTTP GET with SQLite cache (table http_cache) and rate limiting (~2 req/s)."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from typing import Any

import httpx

from perfradar.storage import repo

log = logging.getLogger(__name__)

USER_AGENT = "perfradar-research/0.1"


class CachedClient:
    def __init__(
        self,
        conn: sqlite3.Connection,
        min_interval: float = 0.5,
        timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,
        retries: int = 3,
    ) -> None:
        self.conn = conn
        self.min_interval = min_interval
        self.retries = retries
        self._last = 0.0
        self._lock = threading.Lock()  # rate limiting
        self._db_lock = threading.Lock()  # one sqlite connection shared by threads
        self.client = httpx.Client(
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            timeout=timeout,
            follow_redirects=True,
            transport=transport,
        )

    def get_text(self, url: str, use_cache: bool = True) -> tuple[int, str]:
        if use_cache:
            with self._db_lock:
                hit = repo.cache_get(self.conn, url)
            if hit is not None:
                return hit
        status, body = 0, ""
        for attempt in range(self.retries):
            with self._lock:
                wait = self.min_interval - (time.monotonic() - self._last)
                if wait > 0:
                    time.sleep(wait)
                self._last = time.monotonic()
            try:
                r = self.client.get(url)
                status, body = r.status_code, r.text
            except httpx.HTTPError as e:
                log.warning("GET %s failed: %s", url, e)
                status, body = 0, ""
            if status in (429, 500, 502, 503, 504) or status == 0:
                time.sleep(2**attempt)
                continue
            break
        if status and status < 500 and status != 429:
            with self._db_lock:
                repo.cache_put(self.conn, url, status, body)
        return status, body

    def get_json(self, url: str, use_cache: bool = True) -> Any | None:
        status, body = self.get_text(url, use_cache)
        if status != 200:
            log.debug("GET %s -> %s", url, status)
            return None
        try:
            return json.loads(body)
        except json.JSONDecodeError:
            return None

    def close(self) -> None:
        self.client.close()
