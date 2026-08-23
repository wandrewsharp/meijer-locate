"""Pull product location, price and stock out of arbitrary JSON or HTML.

Nothing here is hardcoded to one Meijer payload shape. We do not know their
schema (and it changes), so instead of a fixed path we search any nested
structure for keys that *are* location fields by exact, normalized name, and
fall back to reading the rendered text. Matching is by exact key name rather
than substring on purpose: "shelfLife" is not a shelf, and "location" on its
own is usually the store's street address.
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterator

from .models import Location, Product, SearchHit

__all__ = [
    "json_blobs_from_html",
    "extract_upc",
    "extract_search_hits",
    "search_hits_from_html",
    "extract_location",
    "extract_price",
    "extract_stock",
    "extract_product",
    "location_from_text",
    "find_path_to_value",
    "dig",
    "visible_text",
]

AISLE_KEYS = {
    "aisle", "aislenumber", "aislename", "aisleid", "aisleloc",
    "aislelocation", "aisledescription", "aisledisplayname",
}
SECTION_KEYS = {"section", "sectionname", "sectionnumber", "bay", "bayname", "zone", "zonename"}
SHELF_KEYS = {"shelf", "shelfnumber", "shelfname", "shelfid", "shelflabel"}
SIDE_KEYS = {"side", "aisleside", "shelfside"}
DEPT_KEYS = {"department", "departmentname", "deptname", "dept", "departmentdescription"}
DESC_KEYS = {
    "locationdescription", "locationtext", "locationname", "locationlabel",
    "instorelocation", "productlocation", "storelocation", "planogramlocation",
    "aisleinfo", "findit",
}
X_KEYS = {"mapx", "xcoordinate", "coordinatex", "x"}
Y_KEYS = {"mapy", "ycoordinate", "coordinatey", "y"}

PRICE_KEYS = [
    "currentprice", "saleprice", "sellingprice", "price", "listprice",
    "regularprice", "baseprice", "pricevalue", "finalprice",
]
STOCK_KEYS = {
    "instock", "isinstock", "available", "isavailable", "instockindicator",
    "stockstatus", "availability", "availabilitystatus", "inventorystatus",
    "instockstatus",
}
NAME_KEYS = ["productname", "displayname", "itemname", "name", "title"]
BRAND_KEYS = ["brandname", "brand", "manufacturer"]
SIZE_KEYS = ["packagesize", "unitsize", "sellsize", "netcontent", "size", "sizedescription"]
ID_KEYS = ["productid", "itemid", "sku", "skuid", "upc", "gtin", "gtin13", "gtin14"]

# Attribute-list payloads: {"name": "Aisle", "value": "12"}
LABEL_KEYS = {"name", "label", "key", "attribute", "attributename", "type", "title"}
VALUE_KEYS = ["value", "values", "text", "displayvalue", "attributevalue", "content"]

_BAD_VALUES = {"", "null", "none", "n/a", "na", "unknown", "undefined", "-1", "0", "false"}
_TAG_RE = re.compile(r"<(script|style)\b[^>]*>.*?</\1>|<[^>]+>", re.S | re.I)
_WS_RE = re.compile(r"[ \t\r\f\v]+")


def normalize_key(key: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(key).lower())


# Keys whose presence marks a dict as a real product record rather than a facet
# or breadcrumb that merely has a name.
_IDENTITY_KEYS = (
    {normalize_key(k) for k in ID_KEYS}
    | {normalize_key(k) for k in PRICE_KEYS}
    | {"brand", "brandname", "productname", "packagesize"}
)


def _clean_scalar(value: Any, max_len: int = 48) -> str | None:
    """Accept only short, meaningful scalars as a location field."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        value = str(value).rstrip("0").rstrip(".") if isinstance(value, float) else str(value)
    if not isinstance(value, str):
        return None
    text = _WS_RE.sub(" ", value).strip()
    if not text or len(text) > max_len or text.lower() in _BAD_VALUES:
        return None
    return text


def walk(obj: Any, path: str = "") -> Iterator[tuple[str, Any]]:
    """Yield (dotted_path, value) for every node in a nested structure."""
    yield path, obj
    if isinstance(obj, dict):
        for key, value in obj.items():
            child = f"{path}.{key}" if path else str(key)
            yield from walk(value, child)
    elif isinstance(obj, list):
        for index, value in enumerate(obj):
            yield from walk(value, f"{path}[{index}]")


def dig(obj: Any, path: str) -> Any:
    """Read a dotted/indexed path produced by `walk`, or None if it's absent."""
    current = obj
    for token in re.findall(r"[^.\[\]]+|\[\d+\]", path):
        if not token:
            continue
        try:
            if token.startswith("["):
                current = current[int(token[1:-1])]
            else:
                current = current[token]
        except (KeyError, IndexError, TypeError):
            return None
    return current


def find_path_to_value(obj: Any, needle: Any) -> str | None:
    """Dotted path of the first node equal to `needle` (used to build field maps)."""
    for path, value in walk(obj):
        if value == needle and path:
            return path
    return None


def _attribute_pair(node: dict[str, Any]) -> tuple[str, str] | None:
    """Read a {"name": "Aisle", "value": "12"} style attribute entry."""
    label = None
    for key, value in node.items():
        if normalize_key(key) in LABEL_KEYS and isinstance(value, str):
            label = normalize_key(value)
            break
    if not label:
        return None
    for want in VALUE_KEYS:
        for key, value in node.items():
            if normalize_key(key) != want:
                continue
            if isinstance(value, list):
                value = next((v for v in value if _clean_scalar(v)), None)
            cleaned = _clean_scalar(value)
            if cleaned:
                return label, cleaned
    return None


def _target_for(label: str) -> str | None:
    """Which location field an attribute label like "Aisle" refers to."""
    if label in AISLE_KEYS:
        return "aisle"
    if label in SECTION_KEYS:
        return "section"
    if label in SHELF_KEYS:
        return "shelf"
    if label in SIDE_KEYS:
        return "side"
    if label in DEPT_KEYS:
        return "department"
    if label in DESC_KEYS:
        return "description"
    return None


def _score_node(node: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """Collect location fields present directly on one dict, and how many hit."""
    found: dict[str, Any] = {}
    for key, value in node.items():
        nkey = normalize_key(key)
        cleaned = _clean_scalar(value)
        if cleaned is None:
            continue
        if nkey in AISLE_KEYS:
            found.setdefault("aisle", cleaned)
        elif nkey in SECTION_KEYS:
            found.setdefault("section", cleaned)
        elif nkey in SHELF_KEYS:
            found.setdefault("shelf", cleaned)
        elif nkey in SIDE_KEYS:
            found.setdefault("side", cleaned)
        elif nkey in DEPT_KEYS:
            found.setdefault("department", cleaned)
        elif nkey in DESC_KEYS:
            found.setdefault("description", cleaned)

    pair = _attribute_pair(node)
    if pair:
        target = _target_for(pair[0])
        if target:
            found.setdefault(target, pair[1])

    # x/y are only coordinates when they sit alongside a real location field.
    if found:
        for key, value in node.items():
            nkey = normalize_key(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                if nkey in X_KEYS:
                    found.setdefault("map_x", float(value))
                elif nkey in Y_KEYS:
                    found.setdefault("map_y", float(value))
    return found, len(found)


def _attribute_sweep(obj: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """Merge {"name": "Aisle", "value": "7"} entries scattered across a list.

    Attribute-list payloads put each field in its own dict, so no single node
    scores well; they only make sense collected together.
    """
    found: dict[str, Any] = {}
    raw: dict[str, Any] = {}
    for _path, node in walk(obj):
        if not isinstance(node, dict):
            continue
        pair = _attribute_pair(node)
        if not pair:
            continue
        target = _target_for(pair[0])
        if target and target not in found:
            found[target] = pair[1]
            raw[pair[0]] = pair[1]
    return found, raw


def extract_location(obj: Any) -> Location | None:
    """Best location record found anywhere in a nested payload."""
    best: dict[str, Any] | None = None
    best_score = 0
    best_raw: dict[str, Any] | None = None
    for _path, node in walk(obj):
        if not isinstance(node, dict):
            continue
        found, score = _score_node(node)
        if score > best_score:
            best, best_score, best_raw = found, score, node
    swept, swept_raw = _attribute_sweep(obj)
    if len(swept) > best_score:
        return Location(**swept, raw=swept_raw or None)
    if not best:
        return None
    raw = {k: v for k, v in (best_raw or {}).items() if isinstance(v, (str, int, float, bool))}
    return Location(**best, raw=raw or None)


def _parse_price(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        price = float(value)
    elif isinstance(value, str):
        match = re.search(r"\d+(?:\.\d{1,2})?", value.replace(",", ""))
        if not match:
            return None
        price = float(match.group())
    else:
        return None
    return price if 0 < price < 100000 else None


def extract_price(obj: Any) -> tuple[float | None, str | None]:
    """First plausible price, preferring current/sale price over list price."""
    for want in PRICE_KEYS:
        for _path, node in walk(obj):
            if not isinstance(node, dict):
                continue
            for key, value in node.items():
                if normalize_key(key) != want:
                    continue
                if isinstance(value, dict):
                    value = value.get("value", value.get("amount"))
                price = _parse_price(value)
                if price is not None:
                    return price, f"${price:.2f}"
    return None, None


def extract_stock(obj: Any) -> tuple[bool | None, str | None]:
    for _path, node in walk(obj):
        if not isinstance(node, dict):
            continue
        for key, value in node.items():
            if normalize_key(key) not in STOCK_KEYS:
                continue
            if isinstance(value, bool):
                return value, "in stock" if value else "out of stock"
            if isinstance(value, str):
                text = value.strip()
                flat = normalize_key(text)
                if not flat:
                    continue
                if "outofstock" in flat or "unavailable" in flat or flat == "false":
                    return False, text
                if "instock" in flat or flat in {"available", "true", "limitedstock", "lowstock"}:
                    return True, text
    return None, None


def _identity_score(node: dict[str, Any]) -> int:
    """How strongly a dict looks like a product record rather than, say, a
    search facet that happens to have a "name"."""
    keys = {normalize_key(key) for key in node}
    return len(keys & _IDENTITY_KEYS)


def extract_product(obj: Any) -> Product:
    """Name, brand, size and id for the product a payload is about.

    Prefers a dict that also carries a barcode, sku or price: plenty of
    unrelated nodes have a "name" (facets, breadcrumbs, store departments), and
    reading one of those would put the wrong item on your screen.
    """
    best_node: dict[str, Any] | None = None
    best_score = 0
    for _path, node in walk(obj):
        if not isinstance(node, dict):
            continue
        score = _identity_score(node)
        if score > best_score and _read_keys(node, NAME_KEYS, 160):
            best_node, best_score = node, score

    def pick(keys: list[str], max_len: int) -> str | None:
        if best_node is not None:
            value = _read_keys(best_node, keys, max_len)
            if value:
                return value
        return _search_keys(obj, keys, max_len)

    return Product(
        name=pick(NAME_KEYS, 160),
        brand=pick(BRAND_KEYS, 64),
        size=pick(SIZE_KEYS, 48),
        product_id=pick(ID_KEYS, 32),
    )


def _read_keys(node: dict[str, Any], keys: list[str], max_len: int) -> str | None:
    """First of `keys` present directly on this dict, in preference order."""
    for want in keys:
        for key, value in node.items():
            if normalize_key(key) != want:
                continue
            if isinstance(value, dict):  # ld+json brand objects
                value = value.get("name")
            cleaned = _clean_scalar(value, max_len=max_len)
            if cleaned:
                return cleaned
    return None


def _search_keys(obj: Any, keys: list[str], max_len: int) -> str | None:
    """Same, but anywhere in the payload -- the fallback when nothing looks
    like a product record."""
    for want in keys:
        for _path, node in walk(obj):
            if not isinstance(node, dict):
                continue
            found = _read_keys(node, [want], max_len)
            if found:
                return found
    return None


def _balanced_json(text: str, start: int) -> str | None:
    """Slice one balanced {...} literal out of a script body."""
    depth = 0
    in_string = False
    escape = False
    quote = ""
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == quote:
                in_string = False
            continue
        if char in "\"'":
            in_string, quote = True, char
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    return None


def json_blobs_from_html(html: str) -> list[Any]:
    """Every JSON island embedded in a page: __NEXT_DATA__, ld+json, state vars.

    These are far more stable than CSS selectors, so we read them first.
    """
    blobs: list[Any] = []
    for match in re.finditer(
        r"<script[^>]*type=[\"'](?:application/(?:ld\+)?json)[\"'][^>]*>(.*?)</script>",
        html,
        re.S | re.I,
    ):
        try:
            blobs.append(json.loads(match.group(1).strip()))
        except (json.JSONDecodeError, ValueError):
            continue
    for match in re.finditer(
        r"(?:window\.)?(?:__NEXT_DATA__|__PRELOADED_STATE__|__INITIAL_STATE__|"
        r"__APOLLO_STATE__|__NUXT__)\s*=\s*",
        html,
    ):
        brace = html.find("{", match.end())
        if brace == -1:
            continue
        candidate = _balanced_json(html, brace)
        if not candidate:
            continue
        try:
            blobs.append(json.loads(candidate))
        except (json.JSONDecodeError, ValueError):
            continue
    return blobs


def visible_text(html: str) -> str:
    text = _TAG_RE.sub(" ", html)
    text = re.sub(r"&nbsp;?", " ", text)
    return _WS_RE.sub(" ", text)


TEXT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("aisle", re.compile(r"\bAisles?\s*[:#]?\s*([A-Za-z]?\d{1,3}[A-Za-z]?)\b", re.I)),
    ("shelf", re.compile(r"\bShelf\s*[:#]?\s*([A-Za-z]?\d{1,3}[A-Za-z]?)\b", re.I)),
    ("section", re.compile(r"\bSection\s*[:#]?\s*([A-Za-z0-9][A-Za-z0-9 \-]{0,15})", re.I)),
    ("description", re.compile(r"(?:Located in|Find it in|In-store location)\s*[:]?\s*"
                               r"([A-Za-z][A-Za-z0-9 &'\-]{2,38})", re.I)),
    ("department", re.compile(r"\bDepartment\s*[:#]\s*([A-Za-z][A-Za-z0-9 &'\-]{2,38})", re.I)),
]


def location_from_text(html_or_text: str) -> Location | None:
    """Last-resort read of the rendered page text."""
    text = visible_text(html_or_text) if "<" in html_or_text else html_or_text
    found: dict[str, Any] = {}
    for field_name, pattern in TEXT_PATTERNS:
        match = pattern.search(text)
        if match:
            cleaned = _clean_scalar(match.group(1))
            if cleaned:
                found.setdefault(field_name, cleaned)
    if not found:
        return None
    # A prose blurb is only interesting when nothing structured matched.
    if found.keys() & {"aisle", "section", "shelf"}:
        found.pop("description", None)
    return Location(**found, raw={"matched_text": text[:400]})


# -- product identity and search results ----------------------------------

UPC_KEYS = {"upc", "upca", "upcnumber", "gtin", "gtin12", "gtin13", "gtin14",
            "barcode", "itemupc", "productupc"}
URL_KEYS = {"url", "producturl", "canonicalurl", "pdpurl", "href", "link", "seourl", "slug"}
_DIGITS_ONLY = re.compile(r"^\d{8,14}$")


def extract_upc(obj: Any) -> str | None:
    """The product's own barcode, so a name match can be cached like any other."""
    for _path, node in walk(obj):
        if not isinstance(node, dict):
            continue
        for key, value in node.items():
            if normalize_key(key) not in UPC_KEYS:
                continue
            text = _clean_scalar(value, max_len=20)
            if text and _DIGITS_ONLY.match(text):
                return text
    return None


def _hit_from_node(node: dict[str, Any]) -> SearchHit | None:
    """Read one search-result tile out of whatever dict shape it arrived in."""
    name = url = None
    for want in NAME_KEYS:
        for key, value in node.items():
            if normalize_key(key) == want:
                name = _clean_scalar(value, max_len=160) or name
                break
        if name:
            break
    if not name:
        return None
    for key, value in node.items():
        if normalize_key(key) in URL_KEYS:
            candidate = _clean_scalar(value, max_len=400)
            if candidate and ("/" in candidate):
                url = candidate
                break
    brand = size = None
    for key, value in node.items():
        nkey = normalize_key(key)
        if brand is None and nkey in {normalize_key(k) for k in BRAND_KEYS}:
            brand = _clean_scalar(value.get("name") if isinstance(value, dict) else value, 64)
        elif size is None and nkey in {normalize_key(k) for k in SIZE_KEYS}:
            size = _clean_scalar(value, 48)
    price, price_text = extract_price(node)
    return SearchHit(
        name=name, url=url or "", upc=extract_upc(node), brand=brand, size=size,
        price_text=price_text if price is not None else None,
    )


def extract_search_hits(obj: Any, limit: int = 10) -> list[SearchHit]:
    """Candidate products from a search response.

    Looks for the longest list of product-shaped dicts anywhere in the payload,
    rather than assuming where a results array lives.
    """
    best: list[SearchHit] = []
    best_score = (0, 0)
    for _path, node in walk(obj):
        if not isinstance(node, list) or len(node) < 1:
            continue
        hits: list[SearchHit] = []
        for entry in node:
            if not isinstance(entry, dict):
                hits = []
                break
            hit = _hit_from_node(entry)
            if hit is None:
                hits = []
                break
            hits.append(hit)
        # Every entry had to look like a product, so a facet or breadcrumb list
        # can't masquerade as search results -- and entries carrying a link or a
        # barcode outrank a longer list of bare names.
        score = (sum(1 for hit in hits if hit.url or hit.upc), len(hits))
        if score > best_score:
            best, best_score = hits, score
    return best[:limit]


def search_hits_from_html(html: str, product_url_pattern: str, limit: int = 10) -> list[SearchHit]:
    """Fallback: read the result tiles straight off the rendered page."""
    hits: list[SearchHit] = []
    seen: set[str] = set()
    for match in re.finditer(r"<a\b([^>]*)>(.*?)</a>", html, re.S | re.I):
        attrs, inner = match.group(1), match.group(2)
        href_match = re.search(r"href=[\"\']([^\"\']+)[\"\']", attrs)
        if not href_match:
            continue
        href = href_match.group(1)
        if not re.search(product_url_pattern, href) or href in seen:
            continue
        name = _WS_RE.sub(" ", visible_text(inner)).strip()
        if not name:
            aria = re.search(r"aria-label=[\"\']([^\"\']+)[\"\']", attrs)
            name = aria.group(1).strip() if aria else ""
        if not name or len(name) > 160:
            continue
        seen.add(href)
        hits.append(SearchHit(name=name, url=href))
        if len(hits) >= limit:
            break
    return hits
