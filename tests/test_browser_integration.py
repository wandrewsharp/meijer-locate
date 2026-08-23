"""Exercise the real browser provider against a local stand-in for meijer.com.

meijer.com itself was unreachable from the machine this was written on, so this
serves the synthetic fixture over HTTP instead. It is not a test of Meijer's
markup -- it is a test that the provider's own machinery works end to end:
Chromium starts with a persistent profile, the store check reads embedded JSON,
search leads to a product page, the XHR recorder catches the page's own API
call, extraction finds the aisle, and capture turns that call into a recipe.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import pytest

from meijer_locate.capture import build_recipe
from meijer_locate.config import Config
from meijer_locate.models import Status
from meijer_locate.providers.base import RateLimiter
from meijer_locate.providers.browser import BrowserProvider

UPC = "012000001772"
FIXTURES = Path(__file__).parent / "fixtures"

HOME_HTML = """<html><head><script id="__NEXT_DATA__" type="application/json">
{"props":{"store":{"storeId":"123","name":"Example Store"}}}</script></head>
<body><header data-testid="store-name">Store #123</header></body></html>"""

SEARCH_HTML = """<html><body><ul>
<li><a href="/shopping/product/example-cola">Example Cola 12 pk</a></li>
<li><a href="/shopping/product/example-cola-2l">Example Cola 2 L</a></li>
</ul>
<script>fetch("/api/v2/search?q=example+cola").then(r => r.json());</script>
</body></html>"""

SEARCH_JSON = {
    "data": {
        "search": {
            "facets": [{"name": "Brand", "count": 2}],
            "products": [
                {"name": "Example Cola 12 pk", "productUrl": "/shopping/product/example-cola",
                 "upc": "012000001772", "price": {"currentPrice": 8.99}},
                {"name": "Example Cola 2 L", "productUrl": "/shopping/product/example-cola-2l",
                 "upc": "012000009999", "price": {"currentPrice": 2.49}},
            ],
        }
    }
}

XHR_SNIPPET = """<script>
fetch("/api/v2/product/%s?storeId=123").then(r => r.json());
</script>""" % UPC

API_JSON = {
    "product": {
        "name": "Example Cola 12 pk",
        "upc": UPC,
        "price": {"currentPrice": 8.99},
        "storeInventory": {"storeId": "123", "aisleNumber": "12", "sectionName": "B"},
    }
}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep pytest output clean
        pass

    def _send(self, body: bytes, content_type: str) -> None:
        self.send_response(200)
        self.send_header("content-type", content_type)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler's interface
        path = urlparse(self.path).path
        if path.startswith("/api/v2/search"):
            self._send(json.dumps(SEARCH_JSON).encode(), "application/json")
        elif path.startswith("/api/"):
            self._send(json.dumps(API_JSON).encode(), "application/json")
        elif path.startswith("/shopping/product/"):
            html = (FIXTURES / "pdp_with_aisle.html").read_text() + XHR_SNIPPET
            self._send(html.encode(), "text/html")
        elif path.startswith("/shopping/search"):
            self._send(SEARCH_HTML.encode(), "text/html")
        elif path == "/":
            self._send(HOME_HTML.encode(), "text/html")
        else:
            self.send_error(404)


@pytest.fixture()
def site():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


@pytest.fixture()
def provider(site, isolated_home):
    cfg = Config(base_url=site, min_interval_seconds=0.0, timeout_seconds=20)
    cfg.selectors_path.parent.mkdir(parents=True, exist_ok=True)
    cfg.selectors_path.write_text(json.dumps({
        "search_url_templates": ["{base}/shopping/search.html?text={upc}"],
        "store_set_url_templates": [],
    }))
    browser = BrowserProvider(cfg, RateLimiter(0.0, 100), headless=True)
    try:
        browser.start()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"no usable Chromium here: {exc}")
    yield browser
    browser.close()


pytestmark = pytest.mark.integration


def test_browser_finds_the_aisle_end_to_end(provider):
    assert provider.ensure_store("123") is True

    result = provider.lookup([UPC], "123")
    assert result.status is Status.LOCATED
    assert result.location.aisle == "12"
    assert result.location.section == "B"
    assert result.product.name == "Example Cola 12 pk"
    assert result.price == 8.99
    assert result.in_stock is True
    assert result.source == "browser"
    assert result.store_confirmed is True


def test_the_pages_own_api_call_becomes_a_reusable_recipe(provider):
    provider.ensure_store("123")
    provider.lookup([UPC], "123")

    recipe = build_recipe(provider.recorder.recordings, [UPC], "123")
    assert recipe is not None, "the XHR the page made should have been captured"
    assert recipe["request"]["url_template"].endswith("/api/v2/product/{upc}?storeId={store_id}")
    assert recipe["field_map"]["aisle"] == "product.storeInventory.aisleNumber"


def test_a_product_without_a_location_is_reported_honestly(provider, monkeypatch):
    """A page with no aisle must come back as "no location", never invented."""
    html = (FIXTURES / "pdp_no_aisle.html").read_text()
    monkeypatch.setattr(provider, "_open_product", lambda upc: True)
    monkeypatch.setattr(type(provider.page), "content", lambda self: html)
    provider.recorder.clear()

    result = provider.lookup(["099999999999"], "123")
    assert result.status is Status.NO_LOCATION
    assert result.location.is_empty
    assert "no aisle" in (result.message or "")


def test_a_typed_name_returns_candidates_from_the_search_response(provider):
    provider.ensure_store("123")
    hits = provider.search("example cola")

    assert [hit.name for hit in hits] == ["Example Cola 12 pk", "Example Cola 2 L"]
    assert [hit.upc for hit in hits] == ["012000001772", "012000009999"]
    assert hits[0].price_text == "$8.99"
    # Relative links from the payload are resolved against the site.
    assert hits[0].url.endswith("/shopping/product/example-cola")
    assert hits[0].url.startswith(provider.cfg.base_url)


def test_a_chosen_candidate_resolves_to_an_aisle(provider):
    provider.ensure_store("123")
    hit = provider.search("example cola")[1]

    result = provider.lookup_hit(hit, "123")
    assert result.status is Status.LOCATED
    assert result.location.aisle == "12"
    assert result.upc == "012000009999"     # carried over from the search hit
    assert result.product.name


def test_search_falls_back_to_page_links_without_a_json_response(provider, monkeypatch):
    """If the site stops returning a JSON search payload, read the tiles."""
    monkeypatch.setattr(provider.recorder, "recordings", [])
    monkeypatch.setattr(type(provider.recorder), "attach", lambda self, page: None)
    hits = provider.search("example cola")
    assert [hit.name for hit in hits][:1] == ["Example Cola 12 pk"]


def test_cookies_are_saved_for_the_fast_path(provider):
    provider.ensure_store("123")
    provider.save_cookies()
    assert provider.cfg.cookies_path.exists()
    assert json.loads(provider.cfg.cookies_path.read_text()) == []
