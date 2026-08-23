import pytest

from meijer_locate import upc


def test_check_digit_matches_known_barcodes():
    # The canonical UPC-A example; check digit 2.
    assert upc.check_digit("03600029145") == "2"
    assert upc.has_valid_check_digit("036000291452")
    assert not upc.has_valid_check_digit("036000291453")


@pytest.mark.parametrize(
    "upce, upca",
    [
        ("01234565", "012345000065"),   # last digit 5-9 rule
        ("04252614", "042100005264"),   # last digit 1 rule
        ("01278907", "012000007897"),   # last digit 0 rule
        ("01245733", "012400000573"),   # last digit 3 rule
        ("01245743", "012450000073"),   # last digit 4 rule
    ],
)
def test_upce_expands_to_upca(upce, upca):
    expanded = upc.upce_to_upca(upce)
    assert expanded == upca
    assert upc.has_valid_check_digit(expanded)


@pytest.mark.parametrize("upce", ["01234565", "04252614", "01278907", "01245733", "01245743"])
def test_upce_check_digit_is_the_upca_check_digit(upce):
    """A printed UPC-E carries the check digit of its expanded UPC-A -- a good
    independent cross-check that the expansion rules are right."""
    assert upc.upce_to_upca(upce)[-1] == upce[-1]


def test_upce_accepts_six_and_seven_digit_forms():
    assert upc.upce_to_upca("123456") == upc.upce_to_upca("0123456")


def test_upce_rejects_bad_number_system():
    with pytest.raises(upc.InvalidUPC):
        upc.upce_to_upca("21234565")


def test_to_upca_handles_gtin_padding_and_missing_check_digit():
    assert upc.to_upca("0036000291452") == "036000291452"
    assert upc.to_upca("00036000291452") == "036000291452"
    assert upc.to_upca("03600029145") == "036000291452"
    # A genuine EAN-13 has no UPC-A form.
    assert upc.to_upca("5901234123457") is None


def test_candidates_are_ordered_and_unique():
    forms = upc.candidates("0-36000-29145-2")
    assert forms[0] == "036000291452"
    assert forms == ["036000291452", "0036000291452", "00036000291452"]
    assert len(forms) == len(set(forms))


def test_candidates_keep_raw_digits_when_not_a_upca():
    forms = upc.candidates("5901234123457")
    assert "5901234123457" in forms


@pytest.mark.parametrize("bad", ["", "abc", "12345", "1" * 15])
def test_candidates_rejects_nonsense(bad):
    with pytest.raises(upc.InvalidUPC):
        upc.candidates(bad)
