"""Replay half of the loop: a captured recipe, sent over real HTTP."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from meijer_locate.config import Config
from meijer_locate.models import Status
from meijer_locate.providers.base import Blocked, ProviderUnavailable, RateLimiter
from meijer_locate.providers.http import HttpProvider

UPC = "012000001772"

PAYLOAD = {
    "product": {
        "name": "Example Cola 12 pk",
        "upc": UPC,
        "price": {"currentPrice": 8.99},
        "fulfillment": {"inStock": True},
        "storeInventory": {"storeId": "123", "aisleNumber": "12", "sectionName": "B"},
    }
}


class Handler(BaseHTTPRequestHandler):
    mode = "ok"
    seen: list[tuple[str, str, str | None]] = []

    def log_message(self, *args):
        pass

    def _reply(self, status: int, body: bytes, content_type: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("content-type", content_type)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle(self):
        length = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(length).decode() if length else None
        Handler.seen.append((self.command, self.path, body))
        if Handler.mode == "blocked":
            return self._reply(403, b"denied", "text/plain")
        if Handler.mode == "notjson":
            return self._reply(200, b"<html>nope</html>", "text/html")
        if Handler.mode == "changed":
            return self._reply(200, json.dumps({"unrelated": True}).encode())
        if Handler.mode == "missing":
            return self._reply(404, b"{}")
        self._reply(200, json.dumps(PAYLOAD).encode())

    do_GET = do_POST = _handle  # noqa: N815 - BaseHTTPRequestHandler's interface


@pytest.fixture()
def api():
    Handler.mode = "ok"
    Handler.seen = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", Handler
    server.shutdown()
    server.server_close()


def make_provider(base: str, method: str = "GET", body_template: str | None = None) -> HttpProvider:
    recipe = {
        "version": 1,
        "request": {
            "method": method,
            "url_template": f"{base}/api/v2/product/{{upc}}?storeId={{store_id}}",
            "headers": {"accept": "application/json"},
            "body_template": body_template,
        },
        "field_map": {"aisle": "product.storeInventory.aisleNumber",
                      "section": "product.storeInventory.sectionName"},
    }
    return HttpProvider(Config(min_interval_seconds=0.0), recipe, RateLimiter(0.0, 50))


def test_replays_the_recipe_and_reads_the_field_map(api):
    base, handler = api
    result = make_provider(base).lookup([UPC], "123")
    assert result.status is Status.LOCATED
    assert (result.location.aisle, result.location.section) == ("12", "B")
    assert result.price == 8.99 and result.in_stock is True
    assert result.source == "api" and result.store_confirmed is True
    assert handler.seen[0][1] == f"/api/v2/product/{UPC}?storeId=123"


def test_substitutes_placeholders_into_post_bodies(api):
    base, handler = api
    provider = make_provider(base, method="POST",
                             body_template='{"upc":"{upc}","store":"{store_id}"}')
    provider.lookup([UPC], "123")
    assert handler.seen[0][0] == "POST"
    assert handler.seen[0][2] == f'{{"upc":"{UPC}","store":"123"}}'


def test_a_403_is_a_block_not_a_silent_miss(api):
    base, handler = api
    handler.mode = "blocked"
    with pytest.raises(Blocked):
        make_provider(base).lookup([UPC], "123")


def test_a_changed_shape_defers_to_the_browser(api):
    base, handler = api
    handler.mode = "changed"
    with pytest.raises(ProviderUnavailable):
        make_provider(base).lookup([UPC], "123")


def test_non_json_responses_defer_to_the_browser(api):
    base, handler = api
    handler.mode = "notjson"
    with pytest.raises(ProviderUnavailable):
        make_provider(base).lookup([UPC], "123")


def test_tries_every_barcode_form_before_giving_up(api):
    base, handler = api
    handler.mode = "missing"
    with pytest.raises(ProviderUnavailable):
        make_provider(base).lookup([UPC, "0" + UPC], "123")
    assert len(handler.seen) == 2


def test_falls_back_to_generic_extraction_without_a_field_map(api):
    base, _handler = api
    provider = make_provider(base)
    provider.recipe["field_map"] = {}
    assert provider.lookup([UPC], "123").location.aisle == "12"


def test_unreachable_host_is_reported_as_unavailable():
    provider = make_provider("http://127.0.0.1:9")  # discard port: nothing listens
    with pytest.raises(ProviderUnavailable):
        provider.lookup([UPC], "123")
