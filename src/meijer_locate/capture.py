"""Learn Meijer's own API by watching the browser use it.

The browser flow always works but is slow. While it runs we record every JSON
response the page fetches, then score those recordings to find the one request
that actually carries the product's in-store location. That request is written
out as a reusable "recipe" (URL/body with the UPC and store id turned back into
placeholders), which the HTTP provider replays on later lookups.

This is why nothing in this project hardcodes a Meijer endpoint: the endpoint is
discovered at runtime and re-discovered whenever it stops working.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .extract import extract_location, extract_product, find_path_to_value

__all__ = ["Recording", "ResponseRecorder", "build_recipe", "write_recipe", "read_recipe"]

RECIPE_VERSION = 1

# Headers worth replaying. Cookies are stored separately; hop-by-hop and
# length headers must not be copied onto a new request.
_KEEP_HEADERS = {
    "accept", "accept-language", "content-type", "referer", "origin",
    "authorization", "x-api-key", "apikey", "x-requested-with",
}
_KEEP_HEADER_PREFIXES = ("x-meijer", "x-store", "x-channel", "x-client")


@dataclass
class Recording:
    url: str
    method: str
    status: int
    request_headers: dict[str, str]
    post_data: str | None
    body: Any
    resource_type: str = ""

    @property
    def text(self) -> str:
        try:
            return json.dumps(self.body)
        except (TypeError, ValueError):
            return ""


@dataclass
class ResponseRecorder:
    """Attach to a Playwright page and keep every JSON response it receives."""

    recordings: list[Recording] = field(default_factory=list)
    max_recordings: int = 400

    def attach(self, page: Any) -> None:
        page.on("response", self._on_response)

    def _on_response(self, response: Any) -> None:
        if len(self.recordings) >= self.max_recordings:
            return
        try:
            content_type = (response.headers or {}).get("content-type", "")
            if "json" not in content_type.lower():
                return
            body = response.json()
        except Exception:  # noqa: BLE001 - a page teardown mid-flight is normal
            return
        request = response.request
        try:
            post_data = request.post_data
        except Exception:  # noqa: BLE001
            post_data = None
        self.recordings.append(
            Recording(
                url=response.url,
                method=request.method,
                status=response.status,
                request_headers=dict(request.headers or {}),
                post_data=post_data,
                body=body,
                resource_type=getattr(request, "resource_type", ""),
            )
        )

    def clear(self) -> None:
        self.recordings.clear()


def _score(rec: Recording, upcs: list[str], store_id: str) -> tuple[int, dict[str, Any]]:
    """How likely is this response to be *the* product-location call?"""
    if rec.status >= 400 or not isinstance(rec.body, (dict, list)):
        return 0, {}
    text = rec.text
    if not text:
        return 0, {}

    score = 0
    detail: dict[str, Any] = {}

    location = extract_location(rec.body)
    if location and not location.is_empty:
        score += 5
        detail["location"] = location
        if location.aisle:
            score += 2

    matched_upc = next((u for u in upcs if u and (u in text or u in rec.url)), None)
    if matched_upc:
        score += 3
        detail["upc"] = matched_upc

    if store_id and (store_id in rec.url or store_id in text):
        score += 1
        detail["store_id"] = store_id

    product = extract_product(rec.body)
    if product.name:
        score += 1
        detail["product"] = product

    # Prefer compact, product-shaped payloads over giant page-config blobs.
    if len(text) > 2_000_000:
        score -= 2
    return score, detail


def _templatize(value: str | None, upc: str | None, store_id: str | None) -> str | None:
    if not value:
        return value
    if upc:
        value = value.replace(upc, "{upc}")
    if store_id:
        value = value.replace(store_id, "{store_id}")
    return value


def _filter_headers(headers: dict[str, str]) -> dict[str, str]:
    keep = {}
    for name, value in headers.items():
        lower = name.lower()
        if lower in _KEEP_HEADERS or lower.startswith(_KEEP_HEADER_PREFIXES):
            keep[name] = value
    return keep


def _field_map(body: Any, location: Any) -> dict[str, str]:
    """Record where each location field lived, so replays can read it directly."""
    mapping: dict[str, str] = {}
    for name in ("aisle", "section", "shelf", "side", "department", "description"):
        value = getattr(location, name, None)
        if not value:
            continue
        path = find_path_to_value(body, value)
        if path:
            mapping[name] = path
    return mapping


def build_recipe(
    recordings: list[Recording],
    upcs: list[str],
    store_id: str,
) -> dict[str, Any] | None:
    """Pick the best recording and turn it into a replayable request."""
    best: tuple[int, Recording, dict[str, Any]] | None = None
    for rec in recordings:
        score, detail = _score(rec, upcs, store_id)
        # A recipe is only useful if it both identifies the product and carries
        # a location; anything less would replay into a useless response.
        if score < 8 or "location" not in detail or "upc" not in detail:
            continue
        if best is None or score > best[0]:
            best = (score, rec, detail)
    if best is None:
        return None

    score, rec, detail = best
    upc = detail.get("upc")
    location = detail["location"]
    return {
        "version": RECIPE_VERSION,
        "captured_at": time.time(),
        "score": score,
        "request": {
            "method": rec.method,
            "url_template": _templatize(rec.url, upc, store_id),
            "headers": _filter_headers(rec.request_headers),
            "body_template": _templatize(rec.post_data, upc, store_id),
        },
        "field_map": _field_map(rec.body, location),
        "sample": {
            "upc": upc,
            "store_id": store_id,
            "location": location.display(),
        },
        "notes": (
            "Captured from a live browser session. Delete this file to force "
            "re-discovery; meijer-locate rewrites it whenever the fast path stops working."
        ),
    }


def write_recipe(path: Path, recipe: dict[str, Any]) -> None:
    """Write the recipe with tight permissions -- it can contain auth headers."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(recipe, indent=2, default=str))
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def read_recipe(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        recipe = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return None
    if not isinstance(recipe, dict) or recipe.get("version") != RECIPE_VERSION:
        return None
    if not (recipe.get("request") or {}).get("url_template"):
        return None
    return recipe


def summarize(recordings: list[Recording], upcs: list[str], store_id: str) -> list[dict[str, Any]]:
    """Human-readable scoring table, for `--debug` when capture finds nothing."""
    rows = []
    for rec in recordings:
        score, detail = _score(rec, upcs, store_id)
        if score <= 0:
            continue
        rows.append(
            {
                "score": score,
                "method": rec.method,
                "url": rec.url[:160],
                "has_location": "location" in detail,
                "has_upc": "upc" in detail,
                "bytes": len(rec.text),
            }
        )
    return sorted(rows, key=lambda r: -r["score"])[:20]
