"""Command line interface."""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from pathlib import Path

from rich.console import Console
from rich.table import Table

from .aisle_sort import sort_by_aisle
from .batch import parse_list
from .cache import Cache
from .config import Config, home_dir, load_config
from .locate import Locator
from .models import Location, LookupResult, Product, Status
from .selectors import DEFAULT_SELECTORS

__all__ = ["main"]

SUBCOMMANDS = ("setup", "cache", "selectors")

EPILOG = """commands:
  setup                 select the store and capture the fast-path endpoint
  cache                 inspect or clear the local cache
  selectors             show or dump the site selectors

examples:
  meijer-locate setup --store 123 --headed
  meijer-locate 012000001772 --store 123
  meijer-locate --list groceries.txt --store 123
  meijer-locate 012000001772 --json --refresh
"""


def _add_common(target: argparse.ArgumentParser) -> None:
    target.add_argument("--store", help="Meijer store number (or set store_id in config.toml)")
    target.add_argument("--headed", action="store_true", help="show the browser window")
    target.add_argument("--debug", action="store_true",
                        help="save page HTML and captured XHR to the debug directory")


def build_lookup_parser() -> argparse.ArgumentParser:
    """The bare `meijer-locate <upc>` form.

    Lookup lives in its own parser rather than under a subparser so a UPC can be
    the first argument -- argparse would otherwise read it as a command name.
    """
    parser = argparse.ArgumentParser(
        prog="meijer-locate",
        description="Find where a product sits inside a specific Meijer store, "
                    "by UPC or by product name.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_common(parser)
    parser.add_argument("term", nargs="?", metavar="UPC|NAME",
                        help="a barcode, or words to search for (e.g. \"diet coke 12 pack\")")
    parser.add_argument("--list", dest="list_path", type=Path,
                        help="file of barcodes, one per line; results are sorted by aisle")
    parser.add_argument("--json", dest="as_json", action="store_true", help="emit JSON")
    parser.add_argument("--csv", dest="as_csv", action="store_true", help="emit CSV")
    parser.add_argument("--refresh", action="store_true", help="ignore cached results")
    parser.add_argument("--no-cache", dest="no_cache", action="store_true",
                        help="neither read nor write the cache")
    parser.add_argument("--api-only", action="store_true",
                        help="use only the captured endpoint; never open a browser")
    parser.add_argument("--dry-run", action="store_true",
                        help="render sample output without contacting Meijer")
    parser.add_argument("--name", action="store_true",
                        help="treat the input as a product name even if it is all digits")
    parser.add_argument("--pick", type=int, metavar="N",
                        help="choose the Nth search result without being asked")
    parser.add_argument("--first", action="store_true",
                        help="always take the top search result (for unattended runs)")
    parser.add_argument("--limit", type=int, default=8, metavar="N",
                        help="how many search results to offer (default: 8)")
    return parser


def build_command_parser(command: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=f"meijer-locate {command}")
    if command == "setup":
        parser.description = "Select the store and capture the fast-path endpoint."
        _add_common(parser)
        parser.add_argument("--upc", default="012000001772",
                            help="a barcode to probe with (default: a common grocery item)")
    elif command == "cache":
        parser.description = "Inspect or clear the local cache."
        parser.add_argument("--clear", action="store_true")
        parser.add_argument("--store", help="limit --clear to one store")
    elif command == "selectors":
        parser.description = "Show or dump the site selectors."
        parser.add_argument("--dump", action="store_true",
                            help="write the defaults to selectors.json for editing")
    return parser


# -- rendering -------------------------------------------------------------

def render_candidates(console: Console, result: LookupResult) -> None:
    """Show what the words matched, so a person can pick the right one."""
    console.print(f'[bold]{len(result.hits)} products match "{result.matched_query}"[/bold] '
                  f'at store #{result.store_id}:')
    table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
    table.add_column("#", justify="right", style="bold")
    table.add_column("Product")
    table.add_column("UPC", style="dim")
    table.add_column("Price", justify="right")
    for index, hit in enumerate(result.hits, start=1):
        table.add_row(str(index), hit.describe(), hit.upc or "—", hit.price_text or "—")
    console.print(table)


def _prompt_for_pick(console: Console, result: LookupResult) -> int | None:
    """Ask which one, when there's a person at the terminal to ask."""
    render_candidates(console, result)
    try:
        answer = input(f"Which one? [1-{len(result.hits)}, or Enter to cancel] ").strip()
    except EOFError:
        return None
    if not answer.isdigit():
        return None
    choice = int(answer)
    return choice if 1 <= choice <= len(result.hits) else None


def _stock_text(result: LookupResult) -> str:
    if result.in_stock is None:
        return "—"
    return result.stock_text or ("in stock" if result.in_stock else "out of stock")


def _describe(result: LookupResult) -> str:
    name = result.label or result.product.name or "—"
    return name if len(name) <= 48 else name[:47] + "…"


def render_table(console: Console, results: list[LookupResult]) -> None:
    table = Table(show_lines=False, header_style="bold")
    table.add_column("Location", style="bold")
    table.add_column("Item")
    table.add_column("UPC", style="dim")
    table.add_column("Price", justify="right")
    table.add_column("Stock")
    table.add_column("Via", style="dim")
    for result in results:
        location = result.location.display()
        if result.status is not Status.LOCATED:
            location = f"[yellow]{result.status.value}[/yellow]"
        table.add_row(
            location,
            _describe(result),
            result.upc,
            result.price_text or "—",
            _stock_text(result),
            result.source + (" (stale price)" if result.stale_price else ""),
        )
    console.print(table)


def render_single(console: Console, result: LookupResult) -> None:
    product = result.product
    title = result.label or product.name or result.upc
    console.print(f"[bold]{title}[/bold]")
    if product.brand or product.size:
        console.print(f"  {' · '.join(x for x in (product.brand, product.size) if x)}", style="dim")
    if result.status is Status.LOCATED:
        console.print(f"  Location : [bold green]{result.location.display()}[/bold green]")
        if result.location.map_x is not None and result.location.map_y is not None:
            console.print(f"  Map pin  : x={result.location.map_x}, y={result.location.map_y}",
                          style="dim")
    else:
        console.print(f"  Location : [yellow]{result.status.value}[/yellow]")
    console.print(f"  Store    : #{result.store_id}"
                  + ("" if result.store_confirmed else "  [yellow](store not confirmed)[/yellow]"))
    if result.price_text:
        console.print(f"  Price    : {result.price_text}"
                      + ("  [yellow](may be stale)[/yellow]" if result.stale_price else ""))
    if result.in_stock is not None:
        console.print(f"  Stock    : {_stock_text(result)}")
    if result.matched_query and (result.product.name or result.label):
        console.print(f'  Matched  : "{result.matched_query}"', style="dim")
    console.print(f"  Source   : {result.source}", style="dim")
    if result.message:
        console.print(f"  Note     : {result.message}", style="yellow")


def render_csv(results: list[LookupResult]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["upc", "status", "location", "aisle", "section", "shelf", "department",
                     "item", "price", "stock", "store", "source"])
    for r in results:
        writer.writerow([
            r.upc, r.status.value, r.location.display(), r.location.aisle or "",
            r.location.section or "", r.location.shelf or "", r.location.department or "",
            r.label or r.product.name or "", r.price if r.price is not None else "",
            _stock_text(r), r.store_id, r.source,
        ])
    return buffer.getvalue()


def emit(console: Console, results: list[LookupResult], args: argparse.Namespace) -> None:
    if args.as_json:
        print(json.dumps([r.to_dict() for r in results], indent=2, default=str))
    elif args.as_csv:
        print(render_csv(results), end="")
    elif len(results) == 1:
        render_single(console, results[0])
    else:
        render_table(console, results)


# -- commands --------------------------------------------------------------

def _resolve_store(args: argparse.Namespace, cfg: Config, console: Console) -> str | None:
    store = getattr(args, "store", None) or cfg.store_id
    if not store:
        console.print(
            "[red]No store selected.[/red] Pass --store <number>, or put "
            f"store_id in {home_dir() / 'config.toml'}.",
        )
        return None
    return str(store)


def _dry_run_results() -> list[LookupResult]:
    """Sample data so output formatting can be checked without any network."""
    return [
        LookupResult(
            upc="012000001772", store_id="123", status=Status.LOCATED, source="dry-run",
            store_confirmed=True, product=Product(name="Example Cola 12 pk", brand="Example"),
            location=Location(aisle="12", section="B"), price=8.99, price_text="$8.99",
            in_stock=True, stock_text="in stock",
        ),
        LookupResult(
            upc="004900002890", store_id="123", status=Status.LOCATED, source="dry-run",
            store_confirmed=True, product=Product(name="Example Potting Soil"),
            location=Location(department="Garden Center"), price=6.49, price_text="$6.49",
        ),
        LookupResult(
            upc="099999999999", store_id="123", status=Status.NO_LOCATION, source="dry-run",
            store_confirmed=True, product=Product(name="Example Seasonal Item"),
            message="Meijer published no aisle for this item at this store",
        ),
    ]


def _items_to_look_up(
    args: argparse.Namespace, console: Console
) -> list[tuple[str, str | None]] | None:
    """(term, label) for each thing asked about, or None (having said why) if there's nothing."""
    if not args.list_path:
        return [(args.term, None)]
    try:
        items = parse_list(args.list_path)
    except (OSError, ValueError) as exc:
        console.print(f"[red]{exc}[/red]")
        return None
    if not items:
        console.print("[yellow]That list has no barcodes in it.[/yellow]")
        return None
    return [(term, label) for term, label, _qty in items]


def _lookup_one(
    locator: Locator, term: str, args: argparse.Namespace, console: Console
) -> LookupResult | None:
    """Look up one term, settling an ambiguous name with --pick or by asking.

    None means the person was asked and cancelled.
    """
    result = locator.lookup(term, None, force_query=args.name)
    if result.status is Status.AMBIGUOUS and args.pick:
        result = locator.lookup_query(result.matched_query or term, None, pick=args.pick)
    if result.status is Status.AMBIGUOUS and sys.stdin.isatty():
        choice = _prompt_for_pick(console, result)
        if choice is None:
            return None
        result = locator.lookup_query(result.matched_query or term, None, pick=choice)
    return result


def _report_ambiguous(
    console: Console, result: LookupResult, args: argparse.Namespace
) -> None:
    if args.as_json or args.as_csv:
        emit(console, [result], args)
        return
    render_candidates(console, result)
    console.print("\nRe-run with [bold]--pick N[/bold] to choose, "
                  "[bold]--first[/bold] to take the top match, "
                  "or give the UPC directly.")


def _print_notes(
    console: Console, notes: list[str], results: list[LookupResult], debug: bool
) -> None:
    if debug:
        for note in notes:
            console.print(f"[dim]note: {note}[/dim]")
        return
    answered = any(r.status in (Status.LOCATED, Status.NO_LOCATION) for r in results)
    explained = any(r.message for r in results)
    if notes and not answered and not explained:
        # Nothing worked and nothing said why -- the note is all we have.
        console.print(f"[yellow]{notes[-1]}[/yellow]")


def cmd_lookup(args: argparse.Namespace, cfg: Config, console: Console) -> int:
    if args.dry_run:
        emit(console, sort_by_aisle(_dry_run_results()), args)
        return 0

    if not args.list_path and not args.term:
        console.print("Give me a UPC or a product name, or --list a file of them. See --help.")
        return 2

    store = _resolve_store(args, cfg, console)
    if store is None:
        return 2
    items = _items_to_look_up(args, console)
    if items is None:
        return 2

    # A list runs unattended, so it takes the top match rather than stopping to
    # ask about every ambiguous name.
    batch = bool(args.list_path)
    with Locator(
        cfg, store,
        use_cache=not args.no_cache,
        refresh=args.refresh,
        headless=not args.headed,
        debug=args.debug,
        allow_browser=not args.api_only,
        name_pick="first" if (args.first or batch) else "ask",
        search_limit=max(1, args.limit),
    ) as locator:
        if batch:
            results = locator.lookup_many(items)
        else:
            result = _lookup_one(locator, args.term, args, console)
            if result is None:
                console.print("[dim]cancelled[/dim]")
                return Status.AMBIGUOUS.exit_code
            results = [result]
        notes = locator.notes

    if len(results) == 1 and results[0].status is Status.AMBIGUOUS:
        _report_ambiguous(console, results[0], args)
        return Status.AMBIGUOUS.exit_code

    if len(results) > 1:
        results = sort_by_aisle(results)
    emit(console, results, args)
    _print_notes(console, notes, results, args.debug)

    if len(results) == 1:
        return results[0].status.exit_code
    return 0 if any(r.status is Status.LOCATED for r in results) else 3


def cmd_setup(args: argparse.Namespace, cfg: Config, console: Console) -> int:
    store = _resolve_store(args, cfg, console)
    if store is None:
        return 2

    console.print(f"Opening Meijer and selecting store #{store} …")
    with Locator(cfg, store, use_cache=False, refresh=True,
                 headless=not args.headed, debug=True) as locator:
        result, recipe = locator.capture_only(args.upc)
        notes = locator.notes

    console.print(f"  store confirmed : {'yes' if result.store_confirmed else 'no'}")
    console.print(f"  probe result    : {result.status.value}"
                  + (f" ({result.location.display()})" if result.status is Status.LOCATED else ""))
    if recipe:
        console.print(f"  fast path       : [green]captured[/green] → {cfg.endpoints_path}")
        console.print(f"                    {recipe['request']['url_template'][:120]}", style="dim")
    else:
        console.print("  fast path       : [yellow]not captured[/yellow] "
                      "(lookups still work through the browser)")
    for note in notes:
        console.print(f"[dim]note: {note}[/dim]")
    if not result.store_confirmed:
        console.print(
            "\n[yellow]Could not confirm the store automatically.[/yellow] Run "
            "`meijer-locate setup --store <n> --headed` and pick the store by hand once — "
            "the browser profile remembers it.")
    console.print(f"\nDebug dumps (page HTML + XHR): {cfg.debug_dir}", style="dim")
    return 0 if result.status is Status.LOCATED else result.status.exit_code


def cmd_cache(args: argparse.Namespace, cfg: Config, console: Console) -> int:
    with Cache(cfg.cache_path) as cache:
        if args.clear:
            removed = cache.clear(args.store)
            console.print(f"Cleared {removed} cached lookup(s).")
        else:
            console.print(f"{cache.count()} cached lookup(s) in {cfg.cache_path}")
    return 0


def cmd_selectors(args: argparse.Namespace, cfg: Config, console: Console) -> int:
    if args.dump:
        cfg.selectors_path.write_text(json.dumps(DEFAULT_SELECTORS, indent=2))
        console.print(f"Wrote editable selectors to {cfg.selectors_path}")
    else:
        console.print_json(json.dumps(DEFAULT_SELECTORS))
        console.print(f"\nOverride file: {cfg.selectors_path} "
                      f"({'present' if cfg.selectors_path.exists() else 'not created yet'})",
                      style="dim")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    command = argv[0] if argv and argv[0] in SUBCOMMANDS else None
    if command:
        args = build_command_parser(command).parse_args(argv[1:])
    else:
        args = build_lookup_parser().parse_args(argv)
    args.command = command

    cfg = load_config()
    console = Console()

    try:
        if command == "setup":
            return cmd_setup(args, cfg, console)
        if command == "cache":
            return cmd_cache(args, cfg, console)
        if command == "selectors":
            return cmd_selectors(args, cfg, console)
        return cmd_lookup(args, cfg, console)
    except KeyboardInterrupt:
        console.print("\ninterrupted", style="dim")
        return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
