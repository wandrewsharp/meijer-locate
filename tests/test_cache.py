import time

from meijer_locate.cache import Cache
from meijer_locate.models import Location, LookupResult, Product, Status


def make_result(**kwargs):
    base = dict(
        upc="012000001772", store_id="123", status=Status.LOCATED,
        product=Product(name="Example Cola", brand="Example"),
        location=Location(aisle="12", section="B"), price=8.99, price_text="$8.99",
        in_stock=True, source="browser",
    )
    base.update(kwargs)
    return LookupResult(**base)


def test_round_trip_preserves_the_result(tmp_path):
    with Cache(tmp_path / "c.db") as cache:
        cache.put(make_result())
        entry = cache.get("123", "012000001772", 168, 12)
    assert entry.result.location.aisle == "12"
    assert entry.result.product.name == "Example Cola"
    assert entry.result.status is Status.LOCATED
    assert entry.result.price == 8.99


def test_location_and_price_age_independently(tmp_path):
    with Cache(tmp_path / "c.db") as cache:
        cache.put(make_result(), now=time.time() - 13 * 3600)
        entry = cache.get("123", "012000001772", 168, 12)
        assert entry.location_fresh is True     # 13h old, 7-day TTL
        assert entry.price_fresh is False       # 13h old, 12h TTL

        cache.put(make_result(), now=time.time() - 8 * 24 * 3600)
        stale = cache.get("123", "012000001772", 168, 12)
        assert stale.location_fresh is False


def test_miss_on_other_store_and_unknown_upc(tmp_path):
    with Cache(tmp_path / "c.db") as cache:
        cache.put(make_result())
        assert cache.get("456", "012000001772", 168, 12) is None
        assert cache.get("123", "000000000000", 168, 12) is None


def test_put_upserts_rather_than_duplicating(tmp_path):
    with Cache(tmp_path / "c.db") as cache:
        cache.put(make_result())
        cache.put(make_result(location=Location(aisle="14")))
        assert cache.count() == 1
        assert cache.get("123", "012000001772", 168, 12).result.location.aisle == "14"


def test_clear_scoped_to_one_store(tmp_path):
    with Cache(tmp_path / "c.db") as cache:
        cache.put(make_result())
        cache.put(make_result(store_id="456"))
        assert cache.clear("456") == 1
        assert cache.count() == 1
