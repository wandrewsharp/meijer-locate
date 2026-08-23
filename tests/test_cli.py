import json

import pytest

from meijer_locate import cli
from meijer_locate.models import Location, LookupResult, Product, SearchHit, Status


class StubLocator:
    """Stands in for the real pipeline so the CLI can be exercised offline."""

    instances = []
    result_status = Status.LOCATED

    hits = []

    def __init__(self, cfg, store_id, **kwargs):
        self.cfg, self.store_id, self.kwargs = cfg, store_id, kwargs
        self.notes = []
        self.requested = []
        self.queries = []
        self.picks = []
        StubLocator.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def _make(self, code, label):
        return LookupResult(
            upc=code, store_id=self.store_id, status=StubLocator.result_status,
            product=Product(name="Example Cola"), location=Location(aisle="12"),
            price=8.99, price_text="$8.99", in_stock=True, source="api",
            store_confirmed=True, label=label,
        )

    def lookup(self, term, label=None, force_query=False):
        self.requested.append((term, label))
        if StubLocator.hits:
            return LookupResult(
                upc="", store_id=self.store_id, status=Status.AMBIGUOUS, source="browser",
                matched_query=term, hits=list(StubLocator.hits), label=label,
            )
        return self._make(term, label)

    def lookup_query(self, query, label=None, pick=None):
        self.queries.append(query)
        self.picks.append(pick)
        hit = StubLocator.hits[pick - 1]
        return self._make(hit.upc, label or hit.name)

    def lookup_many(self, items):
        self.requested = list(items)
        return [self._make(code, label) for code, label in self.requested]


@pytest.fixture(autouse=True)
def stub(monkeypatch):
    StubLocator.instances = []
    StubLocator.result_status = Status.LOCATED
    StubLocator.hits = []
    monkeypatch.setattr(cli, "Locator", StubLocator)
    return StubLocator


def test_dry_run_needs_no_store_and_renders(capsys):
    assert cli.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "Aisle 12" in out and "Garden Center" in out


def test_no_arguments_explains_itself(capsys):
    assert cli.main([]) == 2
    assert "UPC" in capsys.readouterr().out


def test_missing_store_is_an_error_not_a_guess(capsys):
    assert cli.main(["012000001772"]) == 2
    assert "No store selected" in capsys.readouterr().out


def test_single_lookup_prints_the_aisle_and_exits_zero(capsys):
    assert cli.main(["012000001772", "--store", "123"]) == 0
    out = capsys.readouterr().out
    assert "Aisle 12" in out and "#123" in out


def test_json_output_is_machine_readable(capsys):
    assert cli.main(["012000001772", "--store", "123", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload[0]["location"]["aisle"] == "12"
    assert payload[0]["location_display"] == "Aisle 12"
    assert payload[0]["status"] == "located"


def test_csv_output_has_a_header_and_a_row(capsys):
    assert cli.main(["012000001772", "--store", "123", "--csv"]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert lines[0].startswith("upc,status,location")
    assert "012000001772" in lines[1]


def test_exit_code_reflects_a_missing_location(stub):
    stub.result_status = Status.NO_LOCATION
    assert cli.main(["012000001772", "--store", "123"]) == 3


def test_batch_reads_the_list_and_labels_items(tmp_path, capsys, stub):
    path = tmp_path / "list.txt"
    path.write_text("# groceries\n012000001772  Cola\n2 x 036000291452\n")
    assert cli.main(["--list", str(path), "--store", "123"]) == 0
    assert stub.instances[0].requested == [("012000001772", "Cola"), ("036000291452", None)]
    assert "Cola" in capsys.readouterr().out


def test_batch_rejects_a_line_that_is_neither_barcode_nor_name(tmp_path, capsys):
    path = tmp_path / "list.txt"
    path.write_text("!!!\n")
    assert cli.main(["--list", str(path), "--store", "123"]) == 2
    assert "can't read a barcode or product name" in capsys.readouterr().out


def test_flags_reach_the_locator(stub):
    cli.main(["012000001772", "--store", "123", "--headed", "--refresh",
              "--no-cache", "--api-only", "--debug"])
    kwargs = stub.instances[0].kwargs
    assert kwargs == {"use_cache": False, "refresh": True, "headless": False,
                      "debug": True, "allow_browser": False,
                      "name_pick": "ask", "search_limit": 8}


def test_store_can_come_from_the_config_file(tmp_path, monkeypatch, isolated_home):
    isolated_home.mkdir(parents=True, exist_ok=True)
    (isolated_home / "config.toml").write_text('store_id = "456"\n')
    assert cli.main(["012000001772"]) == 0
    assert StubLocator.instances[0].store_id == "456"


def test_selectors_dump_writes_an_editable_file(capsys, isolated_home):
    assert cli.main(["selectors", "--dump"]) == 0
    written = json.loads((isolated_home / "selectors.json").read_text())
    assert "search_url_templates" in written


def test_cache_stats_and_clear(capsys):
    assert cli.main(["cache"]) == 0
    assert "cached lookup" in capsys.readouterr().out
    assert cli.main(["cache", "--clear"]) == 0
    assert "Cleared 0" in capsys.readouterr().out


# -- looking up by product name -------------------------------------------

COLA = SearchHit(name="Diet Coke 12 pk", url="/p/1", upc="049000028904", price_text="$8.99")
BOTTLE = SearchHit(name="Diet Coke 2 L", url="/p/2", upc="049000050103")


def test_a_typed_name_is_passed_straight_through(stub):
    assert cli.main(["diet coke 12 pack", "--store", "123"]) == 0
    assert stub.instances[0].requested == [("diet coke 12 pack", None)]


def test_ambiguous_matches_are_listed_with_how_to_choose(stub, capsys, monkeypatch):
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)
    stub.hits = [COLA, BOTTLE]
    assert cli.main(["diet coke", "--store", "123"]) == 6
    out = capsys.readouterr().out
    assert "2 products match" in out
    assert "Diet Coke 12 pk" in out and "049000050103" in out
    assert "--pick N" in out


def test_pick_resolves_without_prompting(stub, capsys):
    stub.hits = [COLA, BOTTLE]
    assert cli.main(["diet coke", "--store", "123", "--pick", "2"]) == 0
    assert stub.instances[0].picks == [2]
    assert "Aisle 12" in capsys.readouterr().out


def test_first_flag_reaches_the_locator(stub):
    stub.hits = []
    cli.main(["diet coke", "--store", "123", "--first", "--limit", "3"])
    assert stub.instances[0].kwargs["name_pick"] == "first"
    assert stub.instances[0].kwargs["search_limit"] == 3


def test_a_batch_never_stops_to_ask(stub, tmp_path):
    path = tmp_path / "list.txt"
    path.write_text("diet coke\n012000001772\n")
    cli.main(["--list", str(path), "--store", "123"])
    assert stub.instances[0].kwargs["name_pick"] == "first"


def test_an_interactive_terminal_is_prompted(stub, monkeypatch, capsys):
    stub.hits = [COLA, BOTTLE]
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _prompt="": "2")
    assert cli.main(["diet coke", "--store", "123"]) == 0
    assert stub.instances[0].picks == [2]


def test_cancelling_the_prompt_exits_without_choosing(stub, monkeypatch, capsys):
    stub.hits = [COLA, BOTTLE]
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _prompt="": "")
    assert cli.main(["diet coke", "--store", "123"]) == 6
    assert stub.instances[0].picks == []
    assert "cancelled" in capsys.readouterr().out


def test_name_flag_forces_a_search_for_all_digit_input(stub):
    cli.main(["12345", "--store", "123", "--name"])
    assert stub.instances[0].requested == [("12345", None)]


def test_ambiguity_is_machine_readable_too(stub, monkeypatch, capsys):
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)
    stub.hits = [COLA, BOTTLE]
    assert cli.main(["diet coke", "--store", "123", "--json"]) == 6
    payload = json.loads(capsys.readouterr().out)
    assert payload[0]["status"] == "several products match"
    assert [h["upc"] for h in payload[0]["hits"]] == ["049000028904", "049000050103"]
