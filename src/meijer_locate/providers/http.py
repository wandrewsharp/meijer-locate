"""Fast path: replay the request the browser was seen making.

Knows nothing about Meijer on its own -- everything it sends comes from the
recipe that `capture` wrote. If the replay stops matching (shape changed, auth
expired, bot wall), it raises and the caller falls back to the browser, which
then re-captures a fresh recipe.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import httpx

from ..config import Config
from ..extract import dig, extract_location, extract_price, extract_product, extract_stock
from ..models import Location, LookupResult, Status
from .base import Blocked, ProviderUnavailable, RateLimiter

__all__ = ["HttpProvider"]


class HttpProvider:
    name = "api"

    def __init__(self, cfg: Config, recipe: dict[str, Any], limiter: RateLimiter) -> None:
        self.cfg = cfg
        self.recipe = recipe
        self.limiter = limiter
        self._client: httpx.Client | None = None

    def _cookies(self) -> dict[str, str]:
        path: Path = self.cfg.cookies_path
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text())
        except (json.JSONDecodeError, OSError):
            return {}
        return {c["name"]: c["value"] for c in data if "name" in c and "value" in c}

    @property
    def client(self) -> httpx.Client:
        if self._client is None:
            headers = {"user-agent": self.cfg.user_agent}
            headers.update(self.recipe.get("request", {}).get("headers", {}))
            self._client = httpx.Client(
                headers=headers,
                cookies=self._cookies(),
                timeout=self.cfg.timeout_seconds,
                follow_redirects=True,
            )
        return self._client

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def lookup(self, upcs: list[str], store_id: str) -> LookupResult:
        request = self.recipe.get("request") or {}
        url_template = request.get("url_template")
        if not url_template:
            raise ProviderUnavailable("no captured endpoint yet")

        last_error: Exception | None = None
        for upc in upcs:
            url = url_template.replace("{upc}", upc).replace("{store_id}", store_id)
            body = request.get("body_template")
            if body:
                body = body.replace("{upc}", upc).replace("{store_id}", store_id)
            self.limiter.wait()
            try:
                response = self.client.request(
                    request.get("method", "GET"), url, content=body
                )
            except httpx.HTTPError as exc:
                last_error = exc
                continue

            if response.status_code in (401, 403, 429):
                raise Blocked(f"Meijer returned {response.status_code} on the captured endpoint")
            if response.status_code >= 500:
                last_error = ProviderUnavailable(f"upstream {response.status_code}")
                continue
            if response.status_code == 404:
                continue
            try:
                payload = response.json()
            except (json.JSONDecodeError, ValueError) as exc:
                last_error = exc
                continue

            result = self._parse(payload, upc, store_id)
            if result is not None:
                return result

        if last_error:
            raise ProviderUnavailable(f"captured endpoint failed: {last_error}")
        raise ProviderUnavailable("captured endpoint returned nothing usable")

    def _parse(self, payload: Any, upc: str, store_id: str) -> LookupResult | None:
        location = self._location_from_field_map(payload) or extract_location(payload)
        product = extract_product(payload)
        price, price_text = extract_price(payload)
        in_stock, stock_text = extract_stock(payload)

        if location is None and product.name is None:
            # Shape no longer matches what we captured -- let the browser retry.
            return None

        status = (
            Status.LOCATED
            if location is not None and not location.is_empty
            else Status.NO_LOCATION
        )
        return LookupResult(
            upc=upc,
            store_id=store_id,
            status=status,
            product=product,
            location=location or Location(),
            price=price,
            price_text=price_text,
            in_stock=in_stock,
            stock_text=stock_text,
            source=self.name,
            store_confirmed=bool(store_id and store_id in json.dumps(payload, default=str)),
            fetched_at=time.time(),
        )

    def _location_from_field_map(self, payload: Any) -> Location | None:
        field_map = self.recipe.get("field_map") or {}
        if not field_map:
            return None
        values: dict[str, Any] = {}
        for name, path in field_map.items():
            value = dig(payload, path)
            if isinstance(value, (str, int, float)) and not isinstance(value, bool):
                text = str(value).strip()
                if text:
                    values[name] = text
        if not values:
            return None
        return Location(**values, raw={"via": "field_map"})
