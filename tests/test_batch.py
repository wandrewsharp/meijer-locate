import pytest

from meijer_locate.batch import parse_line, parse_list


def test_parses_plain_quantity_and_label_forms():
    assert parse_line("012000001772") == ("012000001772", None, 1)
    assert parse_line("2 x 012000001772") == ("012000001772", None, 2)
    assert parse_line("0-12000-00177-2  Diet Coke # note") == ("0-12000-00177-2", "Diet Coke", 1)


def test_skips_blanks_and_comments():
    assert parse_line("") is None
    assert parse_line("   # shopping list") is None


def test_product_names_are_accepted_as_list_items():
    assert parse_line("diet coke 12 pack") == ("diet coke 12 pack", None, 1)
    assert parse_line("2 x whole milk gallon") == ("whole milk gallon", None, 2)
    assert parse_line("sharp cheddar  # for the chili") == ("sharp cheddar", None, 1)


def test_parse_list_reports_a_line_that_is_neither(tmp_path):
    path = tmp_path / "list.txt"
    path.write_text("012000001772\n\n# comment\n!!!\n")
    with pytest.raises(ValueError, match="list.txt:4"):
        parse_list(path)


def test_parse_list_reads_every_item(tmp_path):
    path = tmp_path / "list.txt"
    path.write_text("# groceries\n012000001772  Cola\n3 x 036000291452\ndiet coke\n")
    assert parse_list(path) == [("012000001772", "Cola", 1), ("036000291452", None, 3),
                                ("diet coke", None, 1)]
