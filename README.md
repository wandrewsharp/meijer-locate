# meijer-locate

Find where a product actually sits inside a specific Meijer store — from its UPC,
or just from its name.

```console
$ meijer-locate 012000001772 --store 123
Example Cola 12 pk
  Example · 12 fl oz / 12 ct
  Location : Aisle 12 · Section B
  Store    : #123
  Price    : $8.99
  Stock    : in stock
  Source   : api

$ meijer-locate "diet coke" --store 123
3 products match "diet coke" at store #123:
#  Product                         UPC           Price
1  Diet Coke, 12 pk 12 fl oz cans  049000028904  $8.99
2  Diet Coke, 2 Liter bottle       049000050103  $2.49
3  Diet Coke Caffeine Free, 12 pk  049000042559  $8.99

Re-run with --pick N to choose, --first to take the top match, or give the UPC directly.
```

## What you should know before relying on it

**Meijer has no public API for this.** Their app has had an in-store product
locator for years (aisle plus a pin on the store map), but there is no
documented endpoint, no developer program, and nothing stable to code against.
This tool therefore works the way a shopper does — it drives meijer.com in a
real browser — and, while doing so, records the site's own network calls and
writes the useful one to a local "recipe" it can replay much faster next time.
Nothing about Meijer's internals is hardcoded here; it is all discovered at
runtime and re-discovered whenever it stops working.

**You will get an aisle, probably not a shelf.** What Meijer publishes is an
aisle, sometimes with a department, section, or map coordinates. A literal
shelf number usually isn't published. The tool reports every location field it
finds and names the granularity it got. When there's no location for an item at
your store, it says so — it never guesses an aisle.

**The site selectors started as educated guesses.** meijer.com was unreachable
from the machine this was built on, so the URL patterns and selectors in
`selectors.py` are candidates tried in order, not observations of their markup.
The parsers are covered by tests against saved pages, and there's a documented
loop below for fixing a miss in minutes without touching code.

This is a personal-use tool hitting undocumented endpoints. It paces itself to
roughly one request a second and caches aggressively, but it is outside
anything Meijer supports and can break whenever they change their site.

## Install

```bash
pip install -e .
playwright install chromium      # once
```

## Use

```bash
# One-time: point the session at your store and try to capture the fast path.
meijer-locate setup --store 123 --headed

# Single item
meijer-locate 012000001772 --store 123

# A whole list, ordered so you can walk the store front to back
meijer-locate --list sample_list.txt --store 123

# Machine-readable
meijer-locate 012000001772 --json
meijer-locate --list sample_list.txt --csv > run.csv
```

```bash
# No barcode? Type the product name.
meijer-locate "diet coke 12 pack" --store 123
meijer-locate "diet coke" --pick 2          # choose from the candidate list
meijer-locate "whole milk" --first          # take the top match, no questions
```

Barcodes can be typed however they're printed — dashes, spaces, a UPC-E short
code, an EAN-13 or GTIN-14. Each is normalized to UPC-A and the other plausible
forms are tried as fallbacks.

**Searching by name.** Anything containing a letter is treated as a search, so
`meijer-locate "sharp cheddar"` just works; `--name` forces a search for input
that's all digits. Since a name can match several products — and the wrong match
would give you a confidently wrong aisle — an ambiguous search lists the
candidates and stops (exit code `6`) rather than guessing. Choose with `--pick N`,
or let it take the top hit with `--first`. At an interactive terminal it simply
asks. Once a name resolves, the name→barcode mapping is cached, so the same
words skip the search next time.

Name search needs the browser, so it's the one thing `--api-only` can't do:
the captured fast path is a product-detail call, keyed by barcode.

List files take either form, one per line, and run unattended (top match wins):

```
012000001772   Diet Coke 12 pk
2 x whole milk gallon
sharp cheddar
```

Useful flags: `--refresh` (ignore the cache), `--no-cache`, `--api-only` (never
open a browser), `--headed` (watch it work), `--debug` (save the page and its
XHR for inspection), `--dry-run` (sample output, no network).

Other commands: `meijer-locate cache [--clear]`, `meijer-locate selectors [--dump]`.

Exit codes: `0` located · `1` error · `2` bad usage · `3` no location published ·
`4` product not found · `5` blocked by a bot check · `6` several products match.

## How a lookup resolves

0. **Name → barcode**, if you typed words: the site's search, with the result
   remembered so the same words resolve instantly next time.
1. **Cache** — SQLite, keyed by store and barcode. Aisles are kept for 7 days,
   prices for 12 hours; they expire independently, so a stale price triggers a
   live check while the known aisle stays available as a fallback.
2. **Captured API** — replays the request the browser was seen making, with
   your barcode and store substituted in. Fast. If the response shape changes,
   the auth expires, or Meijer returns 403/429, it steps aside.
3. **Browser** — Playwright with a persistent profile (so your store choice,
   cookie consent and any bot-check clearance survive between runs). Slower,
   but it works without knowing anything about their internals — and every run
   re-captures the fast path.

Every result reports which of these answered it, in the `Source` line.

## When it can't find the aisle

Most likely a selector guess missed. You can fix that without editing code:

```bash
meijer-locate 012000001772 --store 123 --debug   # writes ~/.meijer-locate/debug/
meijer-locate selectors --dump                   # writes ~/.meijer-locate/selectors.json
```

Open the saved HTML, find how the location is actually marked up, and edit the
matching list in `selectors.json` — it's shallow-merged over the defaults. To
pin the fix permanently, drop the saved page into `tests/fixtures/` and extend
`tests/test_extract.py`; the parsers are all tested offline against fixtures.

If you see a bot-check page, run once with `--headed` and clear it by hand. The
profile remembers.

## Files it writes

Everything lives in `~/.meijer-locate` (override with `MEIJER_LOCATE_HOME`):
`config.toml`, `cache.db`, `profile/`, `endpoints.json` and `cookies.json`
(both `0600` — they can hold session tokens), optional `selectors.json`, and
`debug/`.

`config.toml` covers the store id, headless mode, cache TTLs, request pacing and
the request budget.

## Using it from another project

**Install it as a package:**

```bash
pip install "git+https://github.com/wandrewsharp/meijer-locate.git"
playwright install chromium
```

That gives you both the `meijer-locate` command and the importable package.

**Or vendor it** — it's a self-contained package with three dependencies
(`httpx`, `rich`, `playwright`). Copy `src/meijer_locate/` into your project and
add those to your requirements; nothing outside that directory is needed.

**Call it as a library:**

```python
from meijer_locate import Locator, load_config, Status

with Locator(load_config(), store_id="123") as locator:
    result = locator.lookup("diet coke 12 pack")     # barcode or name

    if result.status is Status.AMBIGUOUS:            # several products matched
        for index, hit in enumerate(result.hits, 1):
            print(index, hit.describe(), hit.upc)
        result = locator.lookup_query("diet coke 12 pack", pick=1)

    print(result.status.value, result.location.display(), result.price)
```

Useful constructor arguments: `use_cache`, `refresh`, `headless`, `debug`,
`allow_browser`, `name_pick` (`"ask"` or `"first"`), `search_limit`. One
`Locator` holds one browser session — reuse it across lookups rather than
creating one per item. Set `MEIJER_LOCATE_HOME` to keep a project's cache,
profile and captured endpoint separate from your own.

**Sharing the link.** This repo is private by default, so a bare link 404s for
anyone else — flip it to public in Settings, or add them as a collaborator, to
actually hand it to someone. For your *own* Claude Code sessions elsewhere, the
repo just needs to be in that session's allowed repositories: ask Claude there
to add it, and grant access in the Claude GitHub settings if it reports it
can't reach it.

## Development

```bash
pip install -e ".[dev]"
pytest                          # everything
pytest -m "not integration"     # skip the ones that drive a real browser
```

The suite covers barcode math against canonical UPC-A/UPC-E pairs, extraction
against saved pages, the cache's independent TTLs, the fallback pipeline with
stubbed providers, name-search disambiguation, recipe capture and replay over
real HTTP, and full browser runs (barcode and name) against a local stand-in
site. No test touches meijer.com.
