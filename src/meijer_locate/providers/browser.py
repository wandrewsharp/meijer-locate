"""Authoritative path: drive meijer.com the way a shopper would.

Slower than the API, but it does not depend on knowing Meijer's internals, and
it is what makes the fast path possible in the first place -- every browser
lookup is recorded so `capture` can mint a fresh recipe.

The session lives in a persistent profile so a store selection, cookie consent
and any bot-check clearance survive between runs. That persistence is what
keeps this usable day to day; the first run may need `--headed` once.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin

from ..capture import ResponseRecorder
from ..config import Config
from ..extract import (
    extract_location,
    extract_search_hits,
    extract_upc,
    extract_price,
    extract_product,
    extract_stock,
    json_blobs_from_html,
    location_from_text,
    search_hits_from_html,
    visible_text,
)
from ..models import Location, LookupResult, Product, SearchHit, Status
from ..selectors import load_selectors
from .base import Blocked, ProviderError, ProviderUnavailable, RateLimiter

__all__ = ["BrowserProvider"]

_SHORT_TIMEOUT = 4000


class BrowserProvider:
    name = "browser"

    def __init__(
        self,
        cfg: Config,
        limiter: RateLimiter,
        headless: bool | None = None,
        debug: bool = False,
    ) -> None:
        self.cfg = cfg
        self.limiter = limiter
        self.headless = cfg.headless if headless is None else headless
        self.debug = debug
        self.selectors = load_selectors(cfg.selectors_path)
        self.recorder = ResponseRecorder()
        self._pw = None
        self._context = None
        self._page = None
        self._store_confirmed = False

    # -- lifecycle ---------------------------------------------------------

    def __enter__(self) -> "BrowserProvider":
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def start(self) -> None:
        if self._context is not None:
            return
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # pragma: no cover - dependency missing
            raise ProviderUnavailable(
                "playwright is not installed; run: pip install playwright && playwright install chromium"
            ) from exc

        self._pw = sync_playwright().start()
        launch: dict[str, Any] = {
            "headless": self.headless,
            "user_agent": self.cfg.user_agent,
            "viewport": {"width": 1400, "height": 1000},
            "locale": "en-US",
        }
        executable = os.environ.get("MEIJER_LOCATE_CHROMIUM")
        if executable:
            launch["executable_path"] = executable
        try:
            self._context = self._pw.chromium.launch_persistent_context(
                str(self.cfg.profile_dir), **launch
            )
        except Exception as exc:  # noqa: BLE001 - surfaces as a clean CLI message
            self.close()
            raise ProviderUnavailable(f"could not start Chromium: {exc}") from exc
        self._context.set_default_timeout(self.cfg.timeout_seconds * 1000)
        self._page = self._context.pages[0] if self._context.pages else self._context.new_page()
        self.recorder.attach(self._page)

    def close(self) -> None:
        for closer in (
            lambda: self._context and self._context.close(),
            lambda: self._pw and self._pw.stop(),
        ):
            try:
                closer()
            except Exception:  # noqa: BLE001 - teardown must not mask real errors
                pass
        self._context = self._page = self._pw = None

    def save_cookies(self) -> None:
        """Hand the HTTP provider the session the browser earned."""
        if self._context is None:
            return
        try:
            cookies = self._context.cookies()
        except Exception:  # noqa: BLE001
            return
        self.cfg.cookies_path.write_text(json.dumps(cookies))
        try:
            os.chmod(self.cfg.cookies_path, 0o600)
        except OSError:
            pass

    # -- page helpers ------------------------------------------------------

    @property
    def page(self) -> Any:
        if self._page is None:
            self.start()
        return self._page

    def _goto(self, url: str) -> Any:
        self.limiter.wait()
        try:
            return self.page.goto(url, wait_until="domcontentloaded")
        except Exception as exc:  # noqa: BLE001 - timeouts are expected sometimes
            raise ProviderUnavailable(f"navigation to {url} failed: {exc}") from exc

    def _click_first(self, keys: str, timeout: int = _SHORT_TIMEOUT) -> bool:
        for selector in self.selectors.get(keys, []):
            try:
                locator = self.page.locator(selector).first
                locator.wait_for(state="visible", timeout=timeout)
                locator.click(timeout=timeout)
                return True
            except Exception:  # noqa: BLE001 - candidate selector simply missed
                continue
        return False

    def _fill_first(self, keys: str, value: str, timeout: int = _SHORT_TIMEOUT) -> bool:
        for selector in self.selectors.get(keys, []):
            try:
                locator = self.page.locator(selector).first
                locator.wait_for(state="visible", timeout=timeout)
                locator.fill(value, timeout=timeout)
                locator.press("Enter")
                return True
            except Exception:  # noqa: BLE001
                continue
        return False

    def _text_of(self, keys: str) -> str:
        chunks = []
        for selector in self.selectors.get(keys, []):
            try:
                for handle in self.page.locator(selector).all()[:5]:
                    text = (handle.inner_text(timeout=1500) or "").strip()
                    if text:
                        chunks.append(text)
            except Exception:  # noqa: BLE001
                continue
        return " | ".join(chunks)

    def _check_blocked(self, html: str) -> None:
        head = html[:4000].lower()
        for marker in self.selectors.get("blocked_markers", []):
            if marker.lower() in head:
                raise Blocked(
                    "Meijer served a bot-check page. Re-run once with --headed and "
                    "clear it by hand; the profile keeps that clearance."
                )

    def _settle(self) -> None:
        try:
            self.page.wait_for_load_state("networkidle", timeout=8000)
        except Exception:  # noqa: BLE001 - a chatty page never goes idle; fine
            pass

    # -- store -------------------------------------------------------------

    def ensure_store(self, store_id: str) -> bool:
        """Point the session at the requested store; report whether we confirmed it."""
        self._goto(self.cfg.base_url)
        self._click_first("cookie_accept_selectors", timeout=2500)
        self._settle()

        if self._store_matches(store_id):
            self._store_confirmed = True
            return True

        for template in self.selectors.get("store_set_url_templates", []):
            url = template.format(base=self.cfg.base_url, store_id=store_id)
            try:
                response = self._goto(url)
            except ProviderUnavailable:
                continue
            if response is not None and response.ok:
                self._settle()
                if self._store_matches(store_id):
                    self._store_confirmed = True
                    return True

        if self._click_first("store_picker_open_selectors"):
            if self._fill_first("store_search_input_selectors", store_id):
                self._settle()
                self._click_first("store_select_button_selectors")
                self._settle()
        self._store_confirmed = self._store_matches(store_id)
        return self._store_confirmed

    def _store_matches(self, store_id: str) -> bool:
        header = self._text_of("current_store_selectors")
        if store_id and store_id in header:
            return True
        try:
            html = self.page.content()
        except Exception:  # noqa: BLE001
            return False
        for blob in json_blobs_from_html(html):
            text = json.dumps(blob, default=str)
            if re.search(rf'"(?:storeId|storeNumber|selectedStore)"\s*:\s*"?{re.escape(store_id)}"?', text):
                return True
        return False

    # -- lookup ------------------------------------------------------------

    def lookup(self, upcs: list[str], store_id: str) -> LookupResult:
        if not self._store_confirmed:
            self.ensure_store(store_id)

        last_html = ""
        for upc in upcs:
            self.recorder.clear()
            if not self._open_product(upc):
                continue
            self._settle()
            html = last_html = self.page.content()
            self._check_blocked(html)
            result = self._result_from_page(html, upc, store_id)
            if result.status in (Status.LOCATED, Status.NO_LOCATION):
                if self.debug:
                    self._dump_debug(upc, html)
                return result

        if self.debug and last_html:
            self._dump_debug(upcs[0], last_html)
        return LookupResult(
            upc=upcs[0],
            store_id=store_id,
            status=Status.NOT_FOUND,
            source=self.name,
            store_confirmed=self._store_confirmed,
            message="no product page found for this barcode at this store",
        )

    def _search_pages(self, term: str):
        """Yield each search-results page the site gives us for a term.

        A generator rather than a single navigation so callers can fall through
        to the next URL template when a page loads but holds no results. The
        site's search box takes words or a barcode; it does not care which.
        """
        encoded = quote(str(term))
        for template in self.selectors.get("search_url_templates", []):
            url = template.format(base=self.cfg.base_url, upc=encoded, query=encoded)
            try:
                response = self._goto(url)
            except ProviderUnavailable:
                continue
            if response is not None and response.status >= 400:
                continue
            self._settle()
            self._check_blocked(self.page.content())
            yield self.page.url

    def search(self, query: str, limit: int = 8) -> list[SearchHit]:
        """Candidate products for a typed product name."""
        pattern = self.selectors.get("product_url_pattern", "/product/")
        self.recorder.clear()

        for current_url in self._search_pages(query):
            # An exact-match search can land straight on a product page.
            if re.search(pattern, current_url):
                html = self.page.content()
                return [SearchHit(name=product_name_from_title(html) or query,
                                  url=current_url, upc=self._upc_on_page(html))]

            hits: list[SearchHit] = []
            for payload in [rec.body for rec in self.recorder.recordings]:
                found = extract_search_hits(payload, limit=limit)
                if len(found) > len(hits):
                    hits = found
            if not hits:
                hits = search_hits_from_html(self.page.content(), pattern, limit=limit)

            resolved = []
            for hit in hits:
                if hit.url and not hit.url.startswith("http"):
                    hit.url = urljoin(self.cfg.base_url, hit.url)
                if hit.url and re.search(pattern, hit.url):
                    resolved.append(hit)
            if resolved:
                return resolved[:limit]
        return []

    def _upc_on_page(self, html: str) -> str | None:
        from ..extract import json_blobs_from_html as _blobs
        for payload in [rec.body for rec in self.recorder.recordings] + _blobs(html):
            found = extract_upc(payload)
            if found:
                return found
        return None

    def lookup_hit(self, hit: SearchHit, store_id: str) -> LookupResult:
        """Open one search result and read its location."""
        self.recorder.clear()
        self._goto(hit.url)
        self._settle()
        html = self.page.content()
        self._check_blocked(html)
        upc = hit.upc or self._upc_on_page(html) or ""
        result = self._result_from_page(html, upc, store_id)
        if not result.product.name and hit.name:
            result.product.name = hit.name
        if self.debug:
            self._dump_debug(upc or "by-name", html)
        return result

    def _open_product(self, term: str) -> bool:
        """Search for a term and land on a product page, if there is one."""
        pattern = self.selectors.get("product_url_pattern", "/product/")
        for current_url in self._search_pages(term):
            if re.search(pattern, current_url):
                return True
            for selector in self.selectors.get("product_link_selectors", []):
                try:
                    link = self.page.locator(selector).first
                    link.wait_for(state="visible", timeout=_SHORT_TIMEOUT)
                    href = link.get_attribute("href")
                    self.limiter.wait()
                    link.click()
                    self._settle()
                    if re.search(pattern, self.page.url) or href:
                        return True
                except Exception:  # noqa: BLE001
                    continue
        return False

    def _result_from_page(self, html: str, upc: str, store_id: str) -> LookupResult:
        """Read the page, most stable signal first: XHR JSON, then embedded
        JSON, then the location widget's text, then the page text."""
        payloads: list[Any] = [rec.body for rec in self.recorder.recordings]
        payloads.extend(json_blobs_from_html(html))

        location: Location | None = None
        product = Product()
        price = price_text = None
        in_stock = stock_text = None

        for payload in payloads:
            if location is None or location.is_empty:
                candidate = extract_location(payload)
                if candidate and not candidate.is_empty:
                    location = candidate
            if not product.name:
                candidate_product = extract_product(payload)
                if candidate_product.name:
                    product = candidate_product
            if price is None:
                price, price_text = extract_price(payload)
            if in_stock is None:
                in_stock, stock_text = extract_stock(payload)

        if location is None or location.is_empty:
            widget = self._text_of("location_text_selectors")
            if widget:
                location = location_from_text(widget) or location
        if location is None or location.is_empty:
            location = location_from_text(visible_text(html)) or location

        if not product.name:
            product.name = product_name_from_title(html)
        product.url = self.page.url

        located = location is not None and not location.is_empty
        return LookupResult(
            upc=upc,
            store_id=store_id,
            status=Status.LOCATED if located else Status.NO_LOCATION,
            product=product,
            location=location or Location(),
            price=price,
            price_text=price_text,
            in_stock=in_stock,
            stock_text=stock_text,
            source=self.name,
            store_confirmed=self._store_confirmed,
            message=None if located else "Meijer published no aisle for this item at this store",
            fetched_at=time.time(),
        )

    def _dump_debug(self, upc: str, html: str) -> None:
        """Save what we saw so a missed selector can be fixed offline."""
        directory: Path = self.cfg.debug_dir
        directory.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        (directory / f"{stamp}-{upc}.html").write_text(html)
        payloads = [
            {"url": rec.url, "method": rec.method, "status": rec.status, "body": rec.body}
            for rec in self.recorder.recordings
        ]
        (directory / f"{stamp}-{upc}.xhr.json").write_text(json.dumps(payloads, indent=2, default=str))

    def raise_if_dead(self) -> None:
        if self._context is None:
            raise ProviderError("browser session is not running")


def product_name_from_title(html: str) -> str | None:
    """Product name from a page title, for the exact-match search case."""
    match = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
    if not match:
        return None
    return re.sub(r"\s*\|\s*Meijer.*$", "", match.group(1)).strip() or None
