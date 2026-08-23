"""UPC/GTIN normalization.

Meijer may index an item as a 12-digit UPC-A, a 13-digit EAN, or a 14-digit GTIN,
and shoppers type barcodes with dashes, spaces, or a leading zero dropped. So we
normalize what we are given and hand the lookup an ordered list of candidate forms
to try rather than betting on one.
"""

from __future__ import annotations

import re

__all__ = [
    "InvalidUPC",
    "looks_like_barcode",
    "is_barcode_input",
    "check_digit",
    "has_valid_check_digit",
    "upce_to_upca",
    "to_upca",
    "candidates",
]

_NON_DIGIT = re.compile(r"[^0-9]")


class InvalidUPC(ValueError):
    """Raised when the input cannot be read as a barcode at all."""


def digits_only(raw: str) -> str:
    return _NON_DIGIT.sub("", raw or "")


def looks_like_barcode(term: str) -> bool:
    """True when the input is digits (and separators) of a plausible length.

    This is what decides whether you asked for a barcode or typed a product
    name, so it deliberately refuses anything carrying letters.
    """
    if not term or re.search(r"[A-Za-z]", term):
        return False
    return 6 <= len(digits_only(term)) <= 14


def is_barcode_input(term: str) -> bool:
    """True when the user typed digits, whether or not they form a valid code.

    This is the dispatch test: digits mean "I am giving you a barcode", so a
    wrong-length number is reported as a bad barcode rather than quietly
    searched for as if it were a product name.
    """
    return bool(term) and not re.search(r"[A-Za-z]", term) and bool(digits_only(term))


def check_digit(body: str) -> str:
    """GTIN check digit for a payload *without* its check digit.

    Works for any GTIN length (UPC-A body of 11, EAN-13 body of 12, GTIN-14 body
    of 13): weight 3 and 1 alternating, starting from the rightmost body digit.
    """
    total = 0
    for i, ch in enumerate(reversed(body)):
        total += int(ch) * (3 if i % 2 == 0 else 1)
    return str((10 - total % 10) % 10)


def has_valid_check_digit(code: str) -> bool:
    code = digits_only(code)
    if len(code) < 8:
        return False
    return check_digit(code[:-1]) == code[-1]


def upce_to_upca(upce: str) -> str:
    """Expand a zero-suppressed UPC-E barcode to its full UPC-A form.

    Accepts the 6-digit payload, the 7-digit (number-system + payload) or the
    8-digit (number-system + payload + check digit) printed form.
    """
    code = digits_only(upce)
    if len(code) == 6:
        system, payload = "0", code
    elif len(code) == 7:
        system, payload = code[0], code[1:]
    elif len(code) == 8:
        system, payload = code[0], code[1:7]
    else:
        raise InvalidUPC(f"not a UPC-E: {upce!r}")
    if system not in ("0", "1"):
        raise InvalidUPC(f"UPC-E number system must be 0 or 1, got {system!r}")

    x = payload
    last = x[5]
    if last in "012":
        body = f"{system}{x[0:2]}{last}0000{x[2:5]}"
    elif last == "3":
        body = f"{system}{x[0:3]}00000{x[3:5]}"
    elif last == "4":
        body = f"{system}{x[0:4]}00000{x[4]}"
    else:  # 5-9
        body = f"{system}{x[0:5]}0000{last}"
    return body + check_digit(body)


def to_upca(raw: str) -> str | None:
    """Best-effort conversion to a 12-digit UPC-A, or None if it isn't one.

    A GTIN-14/EAN-13 is only a UPC-A in disguise when its extra leading digits
    are zeros; otherwise (a genuine EAN) there is no UPC-A form.
    """
    code = digits_only(raw)
    if len(code) == 12:
        return code
    if len(code) in (13, 14):
        stripped = code.lstrip("0")
        padded = stripped.rjust(12, "0")
        return padded if len(padded) == 12 else None
    if len(code) in (6, 7, 8):
        try:
            return upce_to_upca(code)
        except InvalidUPC:
            return None
    if len(code) == 11:
        # 11 digits is a UPC-A with the check digit not typed in.
        return code + check_digit(code)
    return None


def candidates(raw: str) -> list[str]:
    """Ordered, de-duplicated barcode forms to try against Meijer.

    UPC-A first (what Meijer's own search box expects), then the zero-padded
    EAN-13 and GTIN-14 forms, then the digits exactly as given.
    """
    code = digits_only(raw)
    if not code:
        raise InvalidUPC(f"no digits in input: {raw!r}")
    if len(code) < 6:
        raise InvalidUPC(f"too short to be a barcode: {raw!r}")
    if len(code) > 14:
        raise InvalidUPC(f"too long to be a barcode: {raw!r}")

    out: list[str] = []

    def add(value: str | None) -> None:
        if value and value not in out:
            out.append(value)

    upca = to_upca(code)
    add(upca)
    if upca:
        add(upca.rjust(13, "0"))
        add(upca.rjust(14, "0"))
    add(code)
    return out
