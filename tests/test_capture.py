from meijer_locate.capture import Recording, build_recipe, read_recipe, write_recipe


def recording(**kwargs):
    base = dict(
        url="https://www.meijer.com/api/v2/product/012000001772?storeId=123",
        method="GET", status=200,
        request_headers={"accept": "application/json", "cookie": "session=secret",
                         "content-length": "0", "x-meijer-channel": "web"},
        post_data=None,
        body={"product": {"name": "Example Cola", "sku": "012000001772",
                          "inventory": {"aisle": "12"}}},
    )
    base.update(kwargs)
    return Recording(**base)


def test_builds_a_replayable_recipe():
    recipe = build_recipe([recording()], ["012000001772"], "123")
    request = recipe["request"]
    assert request["url_template"] == "https://www.meijer.com/api/v2/product/{upc}?storeId={store_id}"
    assert recipe["field_map"]["aisle"] == "product.inventory.aisle"
    assert recipe["sample"]["location"] == "Aisle 12"


def test_drops_cookies_and_hop_by_hop_headers():
    headers = build_recipe([recording()], ["012000001772"], "123")["request"]["headers"]
    assert "cookie" not in headers and "content-length" not in headers
    assert headers["x-meijer-channel"] == "web"


def test_templatizes_post_bodies():
    rec = recording(method="POST", url="https://www.meijer.com/graphql",
                    post_data='{"variables":{"upc":"012000001772","storeId":"123"}}')
    recipe = build_recipe([rec], ["012000001772"], "123")
    assert recipe["request"]["body_template"] == '{"variables":{"upc":"{upc}","storeId":"{store_id}"}}'


def test_ignores_responses_without_a_location():
    rec = recording(body={"product": {"name": "Example Cola", "sku": "012000001772"}})
    assert build_recipe([rec], ["012000001772"], "123") is None


def test_ignores_responses_that_do_not_identify_the_product():
    rec = recording(url="https://www.meijer.com/api/store/123",
                    body={"store": {"aisle": "12"}})
    assert build_recipe([rec], ["012000001772"], "123") is None


def test_ignores_error_responses():
    assert build_recipe([recording(status=500)], ["012000001772"], "123") is None


def test_picks_the_highest_scoring_recording():
    weak = recording(url="https://www.meijer.com/api/v1/old/012000001772",
                     body={"item": {"aisle": "9"}, "upc": "012000001772"})
    recipe = build_recipe([weak, recording()], ["012000001772"], "123")
    assert "/api/v2/" in recipe["request"]["url_template"]


def test_recipe_survives_a_write_read_cycle(tmp_path):
    path = tmp_path / "endpoints.json"
    original = build_recipe([recording()], ["012000001772"], "123")
    write_recipe(path, original)
    assert oct(path.stat().st_mode)[-3:] == "600"      # may hold an auth header
    assert read_recipe(path)["request"] == original["request"]


def test_read_recipe_rejects_junk_and_missing_files(tmp_path):
    assert read_recipe(tmp_path / "nope.json") is None
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    assert read_recipe(bad) is None
    wrong_version = tmp_path / "old.json"
    wrong_version.write_text('{"version": 0, "request": {"url_template": "x"}}')
    assert read_recipe(wrong_version) is None
