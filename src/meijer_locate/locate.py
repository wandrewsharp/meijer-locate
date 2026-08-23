"""The lookup pipeline: cache, then the captured API, then the browser.

Each layer is allowed to fail. The only thing that never happens is inventing a
location: if no layer produced one, the result says so.
"""

from __future__ import annotations

from typing import Iterable

from .cache import Cache
from .capture import build_recipe, read_recipe, write_recipe
from .config import Config
from .models import LookupResult, SearchHit, Status
from .providers.base import Blocked, ProviderError, ProviderUnavailable, RateLimiter
from .providers.browser import BrowserProvider
from .providers.http import HttpProvider
from .upc import InvalidUPC, candidates, is_barcode_input

__all__ = ["Locator"]


class Locator:
    def __init__(
        self,
        cfg: Config,
        store_id: str,
        use_cache: bool = True,
        refresh: bool = False,
        headless: bool | None = None,
        debug: bool = False,
        allow_browser: bool = True,
        name_pick: str = "ask",
        search_limit: int = 8,
    ) -> None:
        self.cfg = cfg
        self.store_id = str(store_id)
        self.use_cache = use_cache
        self.refresh = refresh
        self.debug = debug
        self.allow_browser = allow_browser
        self.headless = headless
        # "ask" hands the candidates back for a human to choose; "first" takes
        # the top match, which is what a batch list needs to run unattended.
        self.name_pick = name_pick
        self.search_limit = search_limit
        self.limiter = RateLimiter(cfg.min_interval_seconds, cfg.max_requests)
        self.cache = Cache(cfg.cache_path) if use_cache else None
        self._browser: BrowserProvider | None = None
        self._http: HttpProvider | None = None
        self._api_failed = False
        self.notes: list[str] = []

    # -- resources ---------------------------------------------------------

    def close(self) -> None:
        if self._browser is not None:
            self._browser.save_cookies()
            self._browser.close()
            self._browser = None
        if self._http is not None:
            self._http.close()
            self._http = None
        if self.cache is not None:
            self.cache.close()
            self.cache = None

    def __enter__(self) -> "Locator":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _http_provider(self) -> HttpProvider | None:
        if self._api_failed:
            return None
        if self._http is None:
            recipe = read_recipe(self.cfg.endpoints_path)
            if not recipe:
                return None
            self._http = HttpProvider(self.cfg, recipe, self.limiter)
        return self._http

    def _browser_provider(self) -> BrowserProvider:
        if self._browser is None:
            self._browser = BrowserProvider(
                self.cfg, self.limiter, headless=self.headless, debug=self.debug
            )
            self._browser.start()
            self._browser.ensure_store(self.store_id)
        return self._browser

    # -- lookups -----------------------------------------------------------

    def lookup(
        self, term: str, label: str | None = None, force_query: bool = False
    ) -> LookupResult:
        """Look up a barcode, or a product name if that's what you typed."""
        if force_query or not is_barcode_input(term):
            return self.lookup_query(term, label=label)
        try:
            forms = candidates(term)
        except InvalidUPC as exc:
            return LookupResult(
                upc=str(term), store_id=self.store_id, status=Status.ERROR, source="input",
                message=f"{exc} (to search for a product name instead, pass --name)",
                label=label,
            )

        key = forms[0]
        stale: LookupResult | None = None

        if self.cache is not None and not self.refresh:
            entry = self.cache.get(
                self.store_id, key, self.cfg.location_ttl_hours, self.cfg.price_ttl_hours
            )
            if entry and entry.location_fresh:
                if entry.price_fresh:
                    entry.result.source = "cache"
                    entry.result.label = label
                    return entry.result
                # Aisle still good, price too old to quote -- try live, but keep
                # this as the fallback if the live attempt fails.
                stale = entry.result

        result = self._fetch_live(forms, key)
        if result is not None:
            result.label = label
            if self.cache is not None and result.status in (Status.LOCATED, Status.NO_LOCATION):
                self.cache.put(result)
            return result

        if stale is not None:
            stale.source = "cache"
            stale.stale_price = True
            stale.label = label
            stale.message = "live lookup failed; aisle is from cache and the price may be out of date"
            return stale

        return LookupResult(
            upc=key, store_id=self.store_id, status=Status.ERROR, label=label,
            source="none", message="; ".join(self.notes[-2:]) or "no provider could answer",
        )

    def _fetch_live(self, forms: list[str], key: str) -> LookupResult | None:
        http = self._http_provider()
        if http is not None:
            try:
                result = http.lookup(forms, self.store_id)
                result.upc = key
                return result
            except Blocked as exc:
                self._api_failed = True
                self.notes.append(f"api blocked: {exc}")
            except ProviderError as exc:
                self._api_failed = True
                self.notes.append(f"api unusable: {exc}")

        if not self.allow_browser:
            if http is None:
                self.notes.append(
                    "--api-only was requested but no endpoint has been captured yet; "
                    "run `meijer-locate setup --store <n>` once"
                )
            return None

        try:
            browser = self._browser_provider()
            result = browser.lookup(forms, self.store_id)
        except Blocked as exc:
            return LookupResult(
                upc=key, store_id=self.store_id, status=Status.BLOCKED,
                source="browser", message=str(exc),
            )
        except ProviderUnavailable as exc:
            self.notes.append(str(exc))
            return None
        except ProviderError as exc:
            self.notes.append(str(exc))
            return None

        result.upc = key
        if result.status in (Status.LOCATED, Status.NO_LOCATION):
            self._maybe_capture(forms)
        return result

    def _maybe_capture(self, forms: list[str]) -> None:
        """Refresh the fast-path recipe when we don't have one, or it failed."""
        if self._browser is None:
            return
        if read_recipe(self.cfg.endpoints_path) and not self._api_failed:
            return
        recipe = build_recipe(self._browser.recorder.recordings, forms, self.store_id)
        if recipe:
            write_recipe(self.cfg.endpoints_path, recipe)
            self._browser.save_cookies()
            self._api_failed = False
            self._http = None
            self.notes.append(
                f"captured fast-path endpoint: {recipe['request']['url_template'][:100]}"
            )

    # -- lookup by product name -------------------------------------------

    def lookup_query(
        self, query: str, label: str | None = None, pick: int | None = None
    ) -> LookupResult:
        """Resolve typed words to a product, then locate it.

        A name can match several products, and picking the wrong one would give
        you a confidently wrong aisle. So unless a choice is forced (`pick`) or
        the policy is "first", an ambiguous match comes back as AMBIGUOUS with
        the candidates attached rather than a guess.
        """
        query = " ".join(str(query).split())
        if not query:
            return LookupResult(upc="", store_id=self.store_id, status=Status.ERROR,
                                source="input", message="empty search", label=label)

        if self.cache is not None and not self.refresh and pick is None:
            known = self.cache.get_resolution(self.store_id, query, self.cfg.location_ttl_hours)
            if known:
                upc, name = known
                result = self.lookup(upc, label=label or name)
                result.matched_query = query
                return result

        if not self.allow_browser:
            self.notes.append("searching by name needs the browser; --api-only can't do it")
            return LookupResult(upc="", store_id=self.store_id, status=Status.ERROR,
                                source="none", label=label, matched_query=query,
                                message="name search needs the browser (not available with --api-only)")

        try:
            browser = self._browser_provider()
            hits = browser.search(query, limit=self.search_limit)
        except Blocked as exc:
            return LookupResult(upc="", store_id=self.store_id, status=Status.BLOCKED,
                                source="browser", message=str(exc), label=label,
                                matched_query=query)
        except ProviderError as exc:
            self.notes.append(str(exc))
            return LookupResult(upc="", store_id=self.store_id, status=Status.ERROR,
                                source="none", message=str(exc), label=label,
                                matched_query=query)

        if not hits:
            return LookupResult(upc="", store_id=self.store_id, status=Status.NOT_FOUND,
                                source="browser", label=label, matched_query=query,
                                message=f"nothing at store #{self.store_id} matched {query!r}")

        chosen = self._choose(hits, pick)
        if chosen is None:
            return LookupResult(upc="", store_id=self.store_id, status=Status.AMBIGUOUS,
                                source="browser", label=label, matched_query=query,
                                hits=hits,
                                message=f"{len(hits)} products match {query!r}")

        return self._locate_hit(chosen, query, label)

    def _choose(self, hits: list[SearchHit], pick: int | None) -> SearchHit | None:
        if pick is not None:
            return hits[pick - 1] if 1 <= pick <= len(hits) else None
        if len(hits) == 1 or self.name_pick == "first":
            return hits[0]
        return None

    def _locate_hit(self, hit: SearchHit, query: str, label: str | None) -> LookupResult:
        """Open the chosen search result and locate it, reusing the cache when
        the search already told us its barcode."""
        if hit.upc and self.cache is not None and not self.refresh:
            entry = self.cache.get(self.store_id, hit.upc,
                                   self.cfg.location_ttl_hours, self.cfg.price_ttl_hours)
            if entry and entry.location_fresh and entry.price_fresh:
                entry.result.source = "cache"
                entry.result.label = label
                entry.result.matched_query = query
                self._remember(query, entry.result)
                return entry.result

        try:
            result = self._browser_provider().lookup_hit(hit, self.store_id)
        except Blocked as exc:
            return LookupResult(upc=hit.upc or "", store_id=self.store_id, status=Status.BLOCKED,
                                source="browser", message=str(exc), label=label,
                                matched_query=query)
        except ProviderError as exc:
            self.notes.append(str(exc))
            return LookupResult(upc=hit.upc or "", store_id=self.store_id, status=Status.ERROR,
                                source="none", message=str(exc), label=label,
                                matched_query=query)

        result.label = label
        result.matched_query = query
        if result.status in (Status.LOCATED, Status.NO_LOCATION):
            self._maybe_capture([result.upc] if result.upc else [])
            if self.cache is not None and result.upc:
                self.cache.put(result)
            self._remember(query, result)
        return result

    def _remember(self, query: str, result: LookupResult) -> None:
        """Cache name -> barcode so the same words skip the search next time."""
        if self.cache is not None and result.upc:
            self.cache.put_resolution(self.store_id, query, result.upc, result.product.name)

    def lookup_many(self, items: Iterable[tuple[str, str | None]]) -> list[LookupResult]:
        """One shared session for the whole list -- never a browser per item."""
        results = []
        for raw, label in items:
            results.append(self.lookup(raw, label))
        return results

    def capture_only(self, raw_upc: str) -> tuple[LookupResult, dict | None]:
        """Used by `setup`: force the browser path and report what was captured."""
        self.refresh = True
        self._api_failed = True  # skip the fast path so the browser really runs
        result = self.lookup(raw_upc)
        self._api_failed = False
        return result, read_recipe(self.cfg.endpoints_path)
