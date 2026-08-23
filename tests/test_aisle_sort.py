from meijer_locate.aisle_sort import sort_by_aisle
from meijer_locate.models import Location, LookupResult, Status


def make(aisle=None, department=None, upc="0"):
    return LookupResult(
        upc=upc, store_id="123", status=Status.LOCATED if (aisle or department) else Status.NO_LOCATION,
        location=Location(aisle=aisle, department=department),
    )


def test_numeric_aisles_sort_numerically_not_lexically():
    order = [r.location.aisle for r in sort_by_aisle([make("10"), make("2"), make("1")])]
    assert order == ["1", "2", "10"]


def test_named_departments_follow_numbered_aisles_and_blanks_go_last():
    results = sort_by_aisle([
        make(department="Garden Center"), make(), make("7"), make("A3"), make(department="Bakery"),
    ])
    labels = [r.location.aisle or r.location.department or "" for r in results]
    assert labels == ["7", "A3", "Bakery", "Garden Center", ""]


def test_lettered_aisles_group_by_prefix_then_number():
    results = sort_by_aisle([make("B2"), make("A10"), make("A2")])
    assert [r.location.aisle for r in results] == ["A2", "A10", "B2"]
