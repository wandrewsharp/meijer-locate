"""Data shapes shared by every provider."""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any

__all__ = ["Status", "Location", "Product", "SearchHit", "LookupResult"]


class Status(str, Enum):
    """Outcome of one lookup. Values double as the human-facing wording."""

    LOCATED = "located"
    NO_LOCATION = "no location published"
    NOT_FOUND = "product not found"
    AMBIGUOUS = "several products match"
    BLOCKED = "blocked by Meijer"
    ERROR = "error"

    @property
    def exit_code(self) -> int:
        return {
            Status.LOCATED: 0,
            Status.ERROR: 1,
            Status.NO_LOCATION: 3,
            Status.NOT_FOUND: 4,
            Status.BLOCKED: 5,
            Status.AMBIGUOUS: 6,
        }[self]


@dataclass
class Location:
    """Whatever in-store position Meijer published, at whatever granularity.

    Meijer generally publishes an aisle, sometimes a department or section, and
    for some stores map coordinates. `shelf` exists because a few payloads carry
    a shelf/bay field -- it is reported when present and left empty otherwise.
    We never derive one field from another.
    """

    aisle: str | None = None
    section: str | None = None
    shelf: str | None = None
    side: str | None = None
    department: str | None = None
    description: str | None = None
    map_x: float | None = None
    map_y: float | None = None
    raw: dict[str, Any] | None = None

    @property
    def is_empty(self) -> bool:
        return not any(
            [self.aisle, self.section, self.shelf, self.department, self.description]
        )

    def display(self) -> str:
        """Human-readable position that names the granularity it actually has."""
        parts: list[str] = []
        if self.aisle:
            aisle = self.aisle.strip()
            parts.append(aisle if aisle.lower().startswith("aisle") else f"Aisle {aisle}")
        if self.section:
            parts.append(f"Section {self.section}")
        if self.shelf:
            parts.append(f"Shelf {self.shelf}")
        if self.side:
            parts.append(f"{self.side} side")
        if self.department and not self.aisle:
            parts.append(f"Dept: {self.department}")
        elif self.department:
            parts.append(self.department)
        if not parts and self.description:
            parts.append(self.description)
        return " · ".join(parts) if parts else "—"


@dataclass
class Product:
    name: str | None = None
    brand: str | None = None
    size: str | None = None
    product_id: str | None = None
    url: str | None = None


@dataclass
class SearchHit:
    """One candidate product from a name search, before anything is resolved."""

    name: str
    url: str
    upc: str | None = None
    brand: str | None = None
    size: str | None = None
    price_text: str | None = None

    def describe(self) -> str:
        parts = [p for p in (self.brand, self.name, self.size) if p]
        # Brand is often already the first word of the name; don't say it twice.
        if len(parts) > 1 and self.brand and self.name.lower().startswith(self.brand.lower()):
            parts = parts[1:]
        return " · ".join(parts)


@dataclass
class LookupResult:
    upc: str
    store_id: str
    status: Status = Status.ERROR
    product: Product = field(default_factory=Product)
    location: Location = field(default_factory=Location)
    price: float | None = None
    price_text: str | None = None
    in_stock: bool | None = None
    stock_text: str | None = None
    source: str = "unknown"          # cache | api | browser | dry-run
    store_confirmed: bool = False
    stale_price: bool = False
    message: str | None = None
    label: str | None = None          # caller-supplied name from a batch list
    matched_query: str | None = None  # the words you typed, when you typed words
    hits: list[SearchHit] = field(default_factory=list)  # set when AMBIGUOUS
    fetched_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["status"] = self.status.value
        data["location_display"] = self.location.display()
        return data
