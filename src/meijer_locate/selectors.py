"""Site-shape guesses, in one overridable place.

I could not inspect meijer.com while writing this, so every URL template and
selector below is a *candidate* that gets tried in order -- not an assertion
about their markup. When Meijer changes (or when one of these is simply wrong),
drop a `selectors.json` in the meijer-locate home directory overriding just the
keys you need; no code change required. `meijer-locate selectors --dump` writes
the current set out as a starting point.
"""

from __future__ import annotations

import json
from typing import Any

__all__ = ["DEFAULT_SELECTORS", "load_selectors"]

DEFAULT_SELECTORS: dict[str, Any] = {
    "search_url_templates": [
        "{base}/shopping/search.html?text={upc}",
        "{base}/shopping/search?text={upc}",
        "{base}/search?q={upc}",
    ],
    "product_url_pattern": r"/shopping/product/|/product/",
    "product_link_selectors": [
        "a[href*='/shopping/product/']",
        "a[href*='/product/']",
        "[data-testid*='product'] a[href]",
    ],
    "store_set_url_templates": [
        "{base}/shopping/store/{store_id}",
    ],
    "cookie_accept_selectors": [
        "#onetrust-accept-btn-handler",
        "button:has-text('Accept All')",
        "button:has-text('Accept')",
    ],
    "current_store_selectors": [
        "[data-testid*='store-name' i]",
        "[class*='storeName' i]",
        "[data-testid*='fulfillment' i]",
        "header [class*='store' i]",
    ],
    "store_picker_open_selectors": [
        "button:has-text('Select store')",
        "button:has-text('Change store')",
        "[data-testid*='store-selector' i]",
        "button[aria-label*='store' i]",
    ],
    "store_search_input_selectors": [
        "input[placeholder*='ZIP' i]",
        "input[placeholder*='city' i]",
        "input[name*='zip' i]",
        "input[aria-label*='store' i][type='text']",
    ],
    "store_select_button_selectors": [
        "button:has-text('Make this my store')",
        "button:has-text('Shop this store')",
        "button:has-text('Select this store')",
        "button:has-text('Select store')",
    ],
    "location_text_selectors": [
        "[data-testid*='aisle' i]",
        "[class*='aisle' i]",
        "[data-testid*='in-store-location' i]",
        "[class*='inStoreLocation' i]",
        "[data-testid*='product-location' i]",
    ],
    "add_to_list_hint_selectors": [],
    "blocked_markers": [
        "Access Denied",
        "Pardon Our Interruption",
        "unusual traffic",
        "Request unsuccessful. Incapsula",
        "captcha",
    ],
}


def load_selectors(path: Any = None) -> dict[str, Any]:
    """Defaults, shallow-merged with the user's overrides if the file exists."""
    selectors = json.loads(json.dumps(DEFAULT_SELECTORS))  # deep copy
    if path is not None and getattr(path, "exists", lambda: False)():
        try:
            overrides = json.loads(path.read_text())
        except (json.JSONDecodeError, OSError):
            return selectors
        if isinstance(overrides, dict):
            selectors.update(overrides)
    return selectors
