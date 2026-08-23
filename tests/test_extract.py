import json

from meijer_locate import extract


def test_finds_nested_location_and_ignores_lookalike_keys():
    payload = {
        "product": {
            "name": "Example Cola",
            "shelfLife": "180 days",                     # not a shelf
            "store": {"storeId": "123", "location": "1234 Example Rd"},  # not a product location
            "storeInventory": {"aisleNumber": "12", "sectionName": "B", "mapX": 4, "mapY": 9},
        }
    }
    location = extract.extract_location(payload)
    assert location.aisle == "12"
    assert location.section == "B"
    assert location.shelf is None
    assert (location.map_x, location.map_y) == (4.0, 9.0)


def test_reads_attribute_list_payloads():
    payload = {"attributes": [{"name": "Brand", "value": "Example"},
                              {"name": "Aisle", "value": "7"},
                              {"name": "Shelf", "value": "3"}]}
    location = extract.extract_location(payload)
    assert location.aisle == "7"
    assert location.shelf == "3"


def test_rejects_placeholder_values():
    for junk in ("", "  ", "null", "N/A", "unknown", "0"):
        assert extract.extract_location({"aisle": junk}) is None


def test_no_location_returns_none():
    assert extract.extract_location({"product": {"name": "x", "price": 1.0}}) is None


def test_price_prefers_current_over_list():
    payload = {"price": {"listPrice": 9.49, "currentPrice": 8.99}}
    assert extract.extract_price(payload) == (8.99, "$8.99")


def test_price_parses_currency_strings():
    assert extract.extract_price({"offers": {"price": "$1,234.50"}})[0] == 1234.50


def test_stock_from_bool_and_schema_org_string():
    assert extract.extract_stock({"inStock": True})[0] is True
    assert extract.extract_stock({"availability": "https://schema.org/OutOfStock"})[0] is False
    assert extract.extract_stock({"availability": "InStock"})[0] is True
    assert extract.extract_stock({"name": "x"})[0] is None


def test_json_blobs_from_html_reads_next_data_and_ld_json(fixtures):
    html = (fixtures / "pdp_with_aisle.html").read_text()
    blobs = extract.json_blobs_from_html(html)
    assert len(blobs) >= 2
    combined = json.dumps(blobs)
    assert "storeInventory" in combined and "schema.org" in combined


def test_end_to_end_parse_of_product_page(fixtures):
    html = (fixtures / "pdp_with_aisle.html").read_text()
    blobs = extract.json_blobs_from_html(html)
    location = next(loc for loc in (extract.extract_location(b) for b in blobs) if loc)
    assert location.aisle == "12"
    assert location.section == "B"
    price = next(p for p in (extract.extract_price(b)[0] for b in blobs) if p)
    assert price == 8.99
    product = extract.extract_product(blobs[0])
    assert product.name == "Example Cola 12 pk"
    assert product.brand == "Example"


def test_page_without_location_yields_nothing(fixtures):
    html = (fixtures / "pdp_no_aisle.html").read_text()
    for blob in extract.json_blobs_from_html(html):
        assert extract.extract_location(blob) is None
    assert extract.location_from_text(html) is None


def test_text_fallback_reads_rendered_aisle():
    location = extract.location_from_text("<div>Find it in store <b>Aisle 14</b></div>")
    assert location.aisle == "14"


def test_text_fallback_prose_only_when_nothing_structured():
    assert extract.location_from_text("<p>Located in Garden Center</p>").description == "Garden Center"


def test_dig_and_find_path_round_trip():
    payload = {"a": [{"b": {"c": "12"}}]}
    path = extract.find_path_to_value(payload, "12")
    assert path == "a[0].b.c"
    assert extract.dig(payload, path) == "12"
    assert extract.dig(payload, "a[9].b") is None


# -- product identity and search results ----------------------------------

def test_a_search_facet_is_not_mistaken_for_the_product():
    """A facet list has names too; reading one would show the wrong item."""
    payload = {
        "facets": [{"name": "Brand", "count": 2}, {"name": "Dietary", "count": 5}],
        "products": [{"name": "Example Cola 12 pk", "upc": "012000001772",
                      "price": {"currentPrice": 8.99}}],
    }
    assert extract.extract_product(payload).name == "Example Cola 12 pk"


def test_product_details_still_read_from_plain_payloads():
    product = extract.extract_product(
        {"@type": "Product", "name": "LD Cola", "brand": {"@type": "Brand", "name": "Example"}}
    )
    assert (product.name, product.brand) == ("LD Cola", "Example")


def test_extract_upc_finds_the_barcode_and_ignores_other_numbers():
    assert extract.extract_upc({"product": {"storeId": "123", "upc": "012000001772"}}) \
        == "012000001772"
    assert extract.extract_upc({"product": {"gtin13": "0012000001772"}}) == "0012000001772"
    assert extract.extract_upc({"product": {"sku": "AB-99"}}) is None


def test_search_hits_prefer_linked_results_over_bare_name_lists():
    payload = {
        "facets": [{"name": "Brand"}, {"name": "Diet"}, {"name": "Size"}],
        "products": [{"name": "Diet Coke 12 pk", "productUrl": "/shopping/product/1"},
                     {"name": "Diet Coke 2 L", "productUrl": "/shopping/product/2"}],
    }
    hits = extract.extract_search_hits(payload)
    assert [hit.name for hit in hits] == ["Diet Coke 12 pk", "Diet Coke 2 L"]


def test_search_hits_carry_barcode_and_price_when_offered():
    payload = {"results": [{"name": "Diet Coke 12 pk", "url": "/shopping/product/1",
                            "upc": "049000028904", "price": {"currentPrice": 8.99},
                            "brandName": "Coca-Cola"}]}
    hit = extract.extract_search_hits(payload)[0]
    assert (hit.upc, hit.price_text, hit.brand) == ("049000028904", "$8.99", "Coca-Cola")


def test_search_hits_from_html_reads_product_links_only():
    html = ('<a href="/shopping/product/x-1.html"><span>Diet Coke 12 pk</span></a>'
            '<a href="/help">Help</a>'
            '<a href="/shopping/product/x-2.html">Diet Coke 2 L</a>')
    hits = extract.search_hits_from_html(html, r"/shopping/product/")
    assert [hit.name for hit in hits] == ["Diet Coke 12 pk", "Diet Coke 2 L"]


def test_search_hits_are_empty_when_nothing_matches():
    assert extract.extract_search_hits({"message": "no results"}) == []
    assert extract.search_hits_from_html("<p>no results</p>", r"/product/") == []
