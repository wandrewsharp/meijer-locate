"""Pipeline behaviour: cache, then captured API, then browser -- and what
happens when each of those fails. No network, no browser: providers are fakes.
"""

import time
from dataclasses import replace

import pytest

from meijer_locate.cache import Cache
from meijer_locate.capture import Recording, read_recipe
from meijer_locate.config import Config
from meijer_locate.locate import Locator
from meijer_locate.models import Location, LookupResult, Product, SearchHit, Status
from meijer_locate.providers.base import Blocked, ProviderUnavailable


class FakeHttp:
    name = "api"

    def __init__(self, result=None, error=None):
        self.result, self.error, self.calls = result, error, 0

    def lookup(self, upcs, store_id):
        self.calls += 1
        if self.error:
            raise self.error
        # A real provider builds a fresh result per call; copy so the fake
        # cannot hide label/mutation bugs behind a shared object.
        return replace(self.result, upc=upcs[0])

    def close(self):
        pass


class FakeBrowser:
    name = "browser"

    def __init__(self, result=None, error=None, recordings=None, hits=None, search_error=None):
        self.result, self.error, self.calls = result, error, 0
        self.recorder = type("R", (), {"recordings": recordings or []})()
        self.saved = False
        self.hits = hits or []
        self.search_error = search_error
        self.searches: list[str] = []
        self.opened: list[str] = []

    def lookup(self, upcs, store_id):
        self.calls += 1
        if self.error:
            raise self.error
        return self.result

    def search(self, query, limit=8):
        self.searches.append(query)
        if self.search_error:
            raise self.search_error
        return list(self.hits)

    def lookup_hit(self, hit, store_id):
        self.opened.append(hit.url)
        self.calls += 1
        if self.error:
            raise self.error
        return replace(self.result, upc=hit.upc or self.result.upc)

    def save_cookies(self):
        self.saved = True

    def close(self):
        pass


def located(source="browser", **kwargs):
    base = dict(
        upc="012000001772", store_id="123", status=Status.LOCATED, source=source,
        product=Product(name="Example Cola"), location=Location(aisle="12"),
        price=8.99, price_text="$8.99",
    )
    base.update(kwargs)
    return LookupResult(**base)


@pytest.fixture()
def cfg(tmp_path):
    config = Config(min_interval_seconds=0.0)
    assert str(config.home).startswith(str(tmp_path))  # isolated_home fixture is doing its job
    return config


def wire(locator, http=None, browser=None):
    if http is not None:
        locator._http = http
        locator._http_provider = lambda: (None if locator._api_failed else http)
    else:
        locator._http_provider = lambda: None
    if browser is not None:
        locator._browser = browser
        locator._browser_provider = lambda: browser


def test_cache_hit_short_circuits_every_provider(cfg):
    with Cache(cfg.cache_path) as cache:
        cache.put(located(source="browser"))
    http, browser = FakeHttp(located("api")), FakeBrowser(located())
    with Locator(cfg, "123") as locator:
        wire(locator, http, browser)
        result = locator.lookup("012000001772")
    assert result.source == "cache"
    assert (http.calls, browser.calls) == (0, 0)


def test_refresh_bypasses_the_cache(cfg):
    with Cache(cfg.cache_path) as cache:
        cache.put(located())
    http = FakeHttp(located("api"))
    with Locator(cfg, "123", refresh=True) as locator:
        wire(locator, http, FakeBrowser(located()))
        assert locator.lookup("012000001772").source == "api"
    assert http.calls == 1


def test_api_answers_without_starting_a_browser(cfg):
    http, browser = FakeHttp(located("api")), FakeBrowser(located())
    with Locator(cfg, "123") as locator:
        wire(locator, http, browser)
        result = locator.lookup("012000001772")
    assert result.source == "api" and browser.calls == 0


def test_browser_takes_over_when_the_api_recipe_stops_working(cfg):
    http = FakeHttp(error=ProviderUnavailable("shape changed"))
    browser = FakeBrowser(located())
    with Locator(cfg, "123") as locator:
        wire(locator, http, browser)
        result = locator.lookup("012000001772")
        assert any("api unusable" in note for note in locator.notes)
    assert result.source == "browser" and browser.calls == 1


def test_a_successful_browser_run_recaptures_the_fast_path(cfg):
    recording = Recording(
        url="https://www.meijer.com/api/v2/product/012000001772?storeId=123",
        method="GET", status=200, request_headers={"accept": "application/json"},
        post_data=None,
        body={"product": {"name": "Example Cola", "upc": "012000001772",
                          "inventory": {"aisle": "12"}}},
    )
    browser = FakeBrowser(located(), recordings=[recording])
    with Locator(cfg, "123") as locator:
        wire(locator, None, browser)
        locator.lookup("012000001772")
    recipe = read_recipe(cfg.endpoints_path)
    assert recipe["request"]["url_template"].endswith("/product/{upc}?storeId={store_id}")


def test_a_blocked_browser_is_reported_not_swallowed(cfg):
    browser = FakeBrowser(error=Blocked("bot wall"))
    with Locator(cfg, "123") as locator:
        wire(locator, None, browser)
        result = locator.lookup("012000001772")
    assert result.status is Status.BLOCKED
    assert result.status.exit_code == 5


def test_stale_price_falls_back_to_the_cached_aisle_when_live_fails(cfg):
    with Cache(cfg.cache_path) as cache:
        cache.put(located(), now=time.time() - 13 * 3600)  # aisle fresh, price expired
    with Locator(cfg, "123") as locator:
        wire(locator, FakeHttp(error=ProviderUnavailable("down")),
             FakeBrowser(error=ProviderUnavailable("no chromium")))
        result = locator.lookup("012000001772")
    assert result.location.aisle == "12"
    assert result.stale_price is True and result.source == "cache"


def test_api_only_never_opens_a_browser(cfg):
    browser = FakeBrowser(located())
    with Locator(cfg, "123", allow_browser=False) as locator:
        wire(locator, None, browser)
        result = locator.lookup("012000001772")
    assert browser.calls == 0
    assert result.status is Status.ERROR


@pytest.mark.parametrize("bad", ["12345", "1" * 15])
def test_malformed_barcode_never_reaches_a_provider(cfg, bad):
    http, browser = FakeHttp(located("api")), FakeBrowser(located())
    with Locator(cfg, "123") as locator:
        wire(locator, http, browser)
        result = locator.lookup(bad)
    assert result.status is Status.ERROR and result.source == "input"
    assert (http.calls, browser.calls) == (0, 0)


def test_results_are_cached_for_next_time(cfg):
    with Locator(cfg, "123") as locator:
        wire(locator, FakeHttp(located("api")), None)
        locator.lookup("012000001772")
    with Cache(cfg.cache_path) as cache:
        assert cache.get("123", "012000001772", 168, 12).result.location.aisle == "12"


def test_no_location_is_reported_as_such_and_still_cached(cfg):
    result_in = located(status=Status.NO_LOCATION, location=Location())
    with Locator(cfg, "123") as locator:
        wire(locator, FakeHttp(result_in), None)
        result = locator.lookup("012000001772")
    assert result.status is Status.NO_LOCATION
    assert result.status.exit_code == 3
    assert result.location.display() == "—"


def test_batch_shares_one_session(cfg):
    http = FakeHttp(located("api"))
    with Locator(cfg, "123") as locator:
        wire(locator, http, None)
        results = locator.lookup_many([("012000001772", "Cola"), ("036000291452", None)])
    assert [r.label for r in results] == ["Cola", None]
    assert http.calls == 2


# -- looking up by product name -------------------------------------------

COLA = SearchHit(name="Diet Coke 12 pk", url="https://x/shopping/product/1", upc="049000028904")
BOTTLE = SearchHit(name="Diet Coke 2 L", url="https://x/shopping/product/2", upc="049000050103")


def test_typed_words_go_to_search_not_the_barcode_parser(cfg):
    browser = FakeBrowser(located(), hits=[COLA])
    with Locator(cfg, "123") as locator:
        wire(locator, None, browser)
        result = locator.lookup("diet coke 12 pack")
    assert browser.searches == ["diet coke 12 pack"]
    assert result.status is Status.LOCATED
    assert result.matched_query == "diet coke 12 pack"


def test_one_match_resolves_without_asking(cfg):
    browser = FakeBrowser(located(), hits=[COLA])
    with Locator(cfg, "123") as locator:
        wire(locator, None, browser)
        result = locator.lookup_query("diet coke")
    assert result.status is Status.LOCATED
    assert browser.opened == [COLA.url]


def test_several_matches_ask_instead_of_guessing(cfg):
    browser = FakeBrowser(located(), hits=[COLA, BOTTLE])
    with Locator(cfg, "123") as locator:
        wire(locator, None, browser)
        result = locator.lookup_query("diet coke")
    assert result.status is Status.AMBIGUOUS
    assert result.status.exit_code == 6
    assert [h.name for h in result.hits] == ["Diet Coke 12 pk", "Diet Coke 2 L"]
    assert browser.opened == [], "must not open a product page before you choose"


def test_pick_selects_one_of_the_candidates(cfg):
    browser = FakeBrowser(located(), hits=[COLA, BOTTLE])
    with Locator(cfg, "123") as locator:
        wire(locator, None, browser)
        result = locator.lookup_query("diet coke", pick=2)
    assert browser.opened == [BOTTLE.url]
    assert result.upc == BOTTLE.upc


def test_out_of_range_pick_is_still_ambiguous(cfg):
    browser = FakeBrowser(located(), hits=[COLA, BOTTLE])
    with Locator(cfg, "123") as locator:
        wire(locator, None, browser)
        assert locator.lookup_query("diet coke", pick=9).status is Status.AMBIGUOUS


def test_first_policy_takes_the_top_match_for_unattended_runs(cfg):
    browser = FakeBrowser(located(), hits=[COLA, BOTTLE])
    with Locator(cfg, "123", name_pick="first") as locator:
        wire(locator, None, browser)
        result = locator.lookup_query("diet coke")
    assert result.status is Status.LOCATED
    assert browser.opened == [COLA.url]


def test_a_resolved_name_skips_the_search_next_time(cfg):
    browser = FakeBrowser(located(), hits=[COLA])
    with Locator(cfg, "123", name_pick="first") as locator:
        wire(locator, None, browser)
        locator.lookup_query("Diet  COKE")

    http = FakeHttp(located("api"))
    with Locator(cfg, "123") as locator:
        wire(locator, http, FakeBrowser(located(), hits=[COLA]))
        result = locator.lookup_query("diet coke")   # different spacing and case
    assert result.source == "cache"
    assert result.matched_query == "diet coke"
    assert http.calls == 0


def test_no_search_results_is_not_found(cfg):
    with Locator(cfg, "123") as locator:
        wire(locator, None, FakeBrowser(located(), hits=[]))
        result = locator.lookup_query("nonexistent gizmo")
    assert result.status is Status.NOT_FOUND
    assert "nonexistent gizmo" in result.message


def test_name_search_explains_itself_under_api_only(cfg):
    with Locator(cfg, "123", allow_browser=False) as locator:
        wire(locator, None, FakeBrowser(located(), hits=[COLA]))
        result = locator.lookup_query("diet coke")
    assert result.status is Status.ERROR
    assert "api-only" in result.message


def test_a_blocked_search_is_reported(cfg):
    browser = FakeBrowser(located(), search_error=Blocked("bot wall"))
    with Locator(cfg, "123") as locator:
        wire(locator, None, browser)
        assert locator.lookup_query("diet coke").status is Status.BLOCKED


def test_batch_lists_can_mix_barcodes_and_names(cfg):
    browser = FakeBrowser(located(), hits=[COLA, BOTTLE])
    with Locator(cfg, "123", name_pick="first") as locator:
        wire(locator, FakeHttp(located("api")), browser)
        results = locator.lookup_many([("012000001772", None), ("diet coke", "Soda")])
    assert [r.status for r in results] == [Status.LOCATED, Status.LOCATED]
    assert browser.searches == ["diet coke"]
