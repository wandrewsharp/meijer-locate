"""Shopping-list input.

One item per line -- a barcode or just the product's name. Blank lines and `#`
comments are ignored. All of these work:

    012000001772
    2 x 012000001772
    012000001772  Diet Coke 12pk
    0-12000-00177-2   # dashes are fine
    diet coke 12 pack
    2 x whole milk gallon
"""

from __future__ import annotations

import re
from pathlib import Path

__all__ = ["parse_list", "parse_line"]

_HAS_ALNUM = re.compile(r"[A-Za-z0-9]")
_NAME_LINE = re.compile(r"^\s*(?:(?P<qty>\d{1,3})\s*[xX*]\s+)?(?P<term>.+?)\s*$")
_LINE = re.compile(
    r"""^\s*
        (?:(?P<qty>\d{1,3})\s*[xX*]\s*)?      # optional "2 x "
        (?P<code>[0-9][0-9\-\ ]{4,17}[0-9])   # the barcode, dashes/spaces allowed
        \s*(?P<label>.*?)\s*$""",
    re.VERBOSE,
)


def parse_line(line: str) -> tuple[str, str | None, int] | None:
    text = line.split("#", 1)[0].strip()
    if not text:
        return None
    match = _LINE.match(text)
    if match:
        qty = int(match.group("qty") or 1)
        return match.group("code"), match.group("label") or None, qty

    # Not a barcode -- take it as a product name to search for.
    named = _NAME_LINE.match(text)
    if not named or not _HAS_ALNUM.search(named.group("term")):
        return None
    return named.group("term"), None, int(named.group("qty") or 1)


def parse_list(path: Path) -> list[tuple[str, str | None, int]]:
    items: list[tuple[str, str | None, int]] = []
    for number, line in enumerate(path.read_text().splitlines(), start=1):
        parsed = parse_line(line)
        if parsed is None:
            if line.split("#", 1)[0].strip():
                raise ValueError(
                    f"{path}:{number}: can't read a barcode or product name "
                    f"from {line.strip()!r}"
                )
            continue
        items.append(parsed)
    return items
