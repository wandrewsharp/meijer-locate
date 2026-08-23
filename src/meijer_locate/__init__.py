"""Find where a product lives inside a specific Meijer store, by UPC or name.

Using it from your own code:

    from meijer_locate import Locator, load_config

    with Locator(load_config(), store_id="123") as locator:
        result = locator.lookup("012000001772")       # or "diet coke 12 pack"
        print(result.status, result.location.display(), result.price)

`Locator.lookup` takes a barcode or a product name; see `Status` for what came
back and `LookupResult.hits` for the candidates when a name was ambiguous.
"""

from .config import Config, load_config
from .locate import Locator
from .models import Location, LookupResult, Product, SearchHit, Status
from .upc import InvalidUPC, candidates, is_barcode_input

__version__ = "0.1.0"

__all__ = [
    "Config",
    "InvalidUPC",
    "Location",
    "Locator",
    "LookupResult",
    "Product",
    "SearchHit",
    "Status",
    "candidates",
    "is_barcode_input",
    "load_config",
    "__version__",
]
