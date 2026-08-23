"""Order results the way you actually walk the store."""

from __future__ import annotations

import re

from .models import LookupResult

__all__ = ["aisle_sort_key", "sort_by_aisle"]

_NUM = re.compile(r"^(?P<prefix>[A-Za-z]*)\s*(?P<number>\d+)(?P<suffix>[A-Za-z]*)$")


def aisle_sort_key(result: LookupResult) -> tuple:
    """Numeric aisles in numeric order, then lettered aisles, then named
    departments alphabetically, then anything with no location at all.

    Bucketing keeps "Aisle 2" ahead of "Aisle 10" and keeps "Garden Center"
    out of the middle of the numbered run.
    """
    location = result.location
    text = (location.aisle or location.department or location.description or "").strip()
    if not text:
        return (3, "", 0, "")
    match = _NUM.match(text)
    if match:
        prefix = match.group("prefix").upper()
        number = int(match.group("number"))
        suffix = match.group("suffix").upper()
        bucket = 0 if not prefix else 1
        return (bucket, prefix, number, suffix)
    return (2, text.upper(), 0, "")


def sort_by_aisle(results: list[LookupResult]) -> list[LookupResult]:
    return sorted(results, key=aisle_sort_key)
