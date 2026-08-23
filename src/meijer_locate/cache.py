"""On-disk lookup cache.

Location and price age at different rates -- an aisle assignment holds for
weeks, a price does not -- so they are timestamped separately in the same row.
A row whose location is still fresh is worth keeping even when its price has
expired: if a live refresh then fails, we can still tell you the aisle and flag
the price as stale.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .models import Location, LookupResult, Product, SearchHit, Status

__all__ = ["Cache", "CacheEntry", "normalize_query"]


def normalize_query(query: str) -> str:
    """Case- and whitespace-insensitive key, so "Diet Coke" hits "diet  coke"."""
    return " ".join(str(query).lower().split())

SCHEMA = """
CREATE TABLE IF NOT EXISTS lookups (
    store_id            TEXT NOT NULL,
    upc                 TEXT NOT NULL,
    payload             TEXT NOT NULL,
    location_fetched_at REAL NOT NULL,
    price_fetched_at    REAL NOT NULL,
    PRIMARY KEY (store_id, upc)
);
CREATE TABLE IF NOT EXISTS resolutions (
    store_id   TEXT NOT NULL,
    query      TEXT NOT NULL,
    upc        TEXT NOT NULL,
    name       TEXT,
    resolved_at REAL NOT NULL,
    PRIMARY KEY (store_id, query)
);
"""


@dataclass
class CacheEntry:
    result: LookupResult
    location_fresh: bool
    price_fresh: bool


class Cache:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path))
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "Cache":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def get(
        self,
        store_id: str,
        upc: str,
        location_ttl_hours: float,
        price_ttl_hours: float,
        now: float | None = None,
    ) -> CacheEntry | None:
        now = time.time() if now is None else now
        row = self._conn.execute(
            "SELECT payload, location_fetched_at, price_fetched_at "
            "FROM lookups WHERE store_id = ? AND upc = ?",
            (store_id, upc),
        ).fetchone()
        if not row:
            return None
        payload, location_at, price_at = row
        try:
            result = _result_from_json(json.loads(payload))
        except (json.JSONDecodeError, TypeError, ValueError, KeyError):
            return None
        return CacheEntry(
            result=result,
            location_fresh=(now - location_at) <= location_ttl_hours * 3600,
            price_fresh=(now - price_at) <= price_ttl_hours * 3600,
        )

    def put(self, result: LookupResult, now: float | None = None) -> None:
        now = time.time() if now is None else now
        self._conn.execute(
            "INSERT INTO lookups (store_id, upc, payload, location_fetched_at, price_fetched_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(store_id, upc) DO UPDATE SET "
            "payload = excluded.payload, "
            "location_fetched_at = excluded.location_fetched_at, "
            "price_fetched_at = excluded.price_fetched_at",
            (result.store_id, result.upc, json.dumps(result.to_dict()), now, now),
        )
        self._conn.commit()

    def get_resolution(
        self, store_id: str, query: str, ttl_hours: float, now: float | None = None
    ) -> tuple[str, str | None] | None:
        """The barcode a product name resolved to last time, if still fresh."""
        now = time.time() if now is None else now
        row = self._conn.execute(
            "SELECT upc, name, resolved_at FROM resolutions WHERE store_id = ? AND query = ?",
            (store_id, normalize_query(query)),
        ).fetchone()
        if not row:
            return None
        upc, name, resolved_at = row
        if (now - resolved_at) > ttl_hours * 3600:
            return None
        return upc, name

    def put_resolution(
        self, store_id: str, query: str, upc: str, name: str | None, now: float | None = None
    ) -> None:
        now = time.time() if now is None else now
        self._conn.execute(
            "INSERT INTO resolutions (store_id, query, upc, name, resolved_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(store_id, query) DO UPDATE SET "
            "upc = excluded.upc, name = excluded.name, resolved_at = excluded.resolved_at",
            (store_id, normalize_query(query), upc, name, now),
        )
        self._conn.commit()

    def clear(self, store_id: str | None = None) -> int:
        if store_id:
            cursor = self._conn.execute("DELETE FROM lookups WHERE store_id = ?", (store_id,))
            self._conn.execute("DELETE FROM resolutions WHERE store_id = ?", (store_id,))
        else:
            cursor = self._conn.execute("DELETE FROM lookups")
            self._conn.execute("DELETE FROM resolutions")
        self._conn.commit()
        return cursor.rowcount

    def count(self) -> int:
        return self._conn.execute("SELECT COUNT(*) FROM lookups").fetchone()[0]


def _result_from_json(data: dict[str, Any]) -> LookupResult:
    location = Location(**{k: v for k, v in (data.get("location") or {}).items()
                           if k in Location.__dataclass_fields__})
    product = Product(**{k: v for k, v in (data.get("product") or {}).items()
                         if k in Product.__dataclass_fields__})
    known = {k: v for k, v in data.items()
             if k in LookupResult.__dataclass_fields__
             and k not in ("location", "product", "status", "hits")}
    known["hits"] = [
        SearchHit(**{k: v for k, v in hit.items() if k in SearchHit.__dataclass_fields__})
        for hit in (data.get("hits") or [])
    ]
    known["status"] = Status(data.get("status", Status.ERROR.value))
    return LookupResult(location=location, product=product, **known)
