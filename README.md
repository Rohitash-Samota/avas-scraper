# avas-scraper

Two collectors over one polite HTTP layer.

| Collector | Command | What it answers | Where it lands |
|---|---|---|---|
| **Price** | `avas-collect` | "What does cement cost in Jaipur this week?" | `PENDING` price submissions on the `SCRAPER` channel |
| **Catalogue** | `avas-catalog` | "What construction products exist, and what does each listing say?" | `PENDING` products in `catalog_material_products` |

Both honour robots.txt, pace themselves per host and approve nothing. The rest of this file covers
the price collector first; the catalogue collector is documented under
[Catalogue collection](#catalogue-collection).

## What it is, and what it is not

Every row this produces is an **observation**, not a price. It is posted as a `PENDING` submission on
the `SCRAPER` channel and cannot influence a customer estimate until an administrator approves it.
That mirrors the AVAS specification, which classes marketplace listings as *Tier 3 — market
observation* and states they "should not directly determine customer pricing".

The collector has no code path that approves its own output. `PricingService` also ranks channels, so
even after approval a collected row is only priced from when no higher-trust evidence exists for the
same requirement.

## What it collects

The catalogue in `src/avas_scraper/catalogue.py` lists every material a quantity takeoff asks for —
cement, TMT steel, bricks and AAC blocks, sand and stone aggregate, tiles, paint, doors, sanitaryware,
electrical and plumbing points, waterproofing, and the two labour rates. Collecting bricks alone left
seventeen of the eighteen lines in a customer's estimate priced from the administrator's blended
per-square-foot allowance.

Each entry is written in the **takeoff's** vocabulary, not the supplier's. AVAS prices a line only
from evidence whose item type, category, unit and quality tier all match the requirement, so a row
filed as `BRICK` per `1000_NOS` is approved, visible in the admin queue, and never used by any
estimate. The collector therefore restates a listing into the takeoff's unit where the two are exact
multiples — `₹7,200 / 1000 Pieces` becomes `₹7.20` per `EACH` — and carries the original wording in
the specification so the reviewer sees what was done. Units that are *not* multiples of one another
(cubic feet and cubic metres) are never folded together; such a listing is skipped instead.

Each entry also carries its own plausibility band. A single global range wide enough to admit a ₹500
cement bag also admits a ₹500 brick, and a queue where most rows are obviously wrong stops being
read carefully.

## Sources

| Source | Mechanism |
|---|---|
| IndiaMART directory | Reads the public per-city, per-material directories at `https://dir.indiamart.com/<city>/<material>.html` |
| Google | **Programmable Search JSON API** (official, keyed). SERP pages are never scraped |

Set `AVAS_SCRAPER_CITIES` and `AVAS_SCRAPER_MATERIALS` to narrow a run; both default to everything
(`Jaipur`, and the whole catalogue). An unknown material code fails the run rather than collecting
nothing, because a run that silently found nothing looks exactly like one that was blocked.

Google's terms prohibit scraping result pages, and a server IP attempting it gets CAPTCHAd quickly,
so the keyed API is the only path that works in production. Without `AVAS_SCRAPER_GOOGLE_API_KEY`
and `AVAS_SCRAPER_GOOGLE_CSE_ID` the Google source is simply skipped.

**Before pointing this at any site, confirm its terms of service permit automated access.**
Honouring `robots.txt` is necessary but is not on its own consent.

## Behaviour toward the sites it reads

- `robots.txt` is fetched, cached per origin and honoured (`AVAS_SCRAPER_RESPECT_ROBOTS=false`
  overrides this — an explicit and logged operator decision).
- One request per host at a time, with a minimum gap (`AVAS_SCRAPER_REQUEST_DELAY_SECONDS`, 2s).
- `429` and `5xx` are treated as "slow down": bounded retries with linear backoff, then give up.
- A descriptive `User-Agent` with a contact address. Do not blank it.

Adapters cannot bypass any of this: they are handed a `Fetcher` and have no other network access.

## Usage

```bash
uv venv --python 3.13
uv pip install -e ".[test]"

export AVAS_SCRAPER_API_BASE_URL=http://127.0.0.1:8080
export AVAS_SCRAPER_API_TOKEN=<administrator bearer token>
export AVAS_SCRAPER_CITIES='["Jaipur","Udaipur"]'   # optional; defaults to Jaipur
export AVAS_SCRAPER_MATERIALS='["CEMENT","STEEL"]'  # optional; defaults to the whole catalogue

uv run avas-collect --dry-run    # preview, no network writes to AVAS
uv run avas-collect              # file observations into the review queue
```

An **administrator** token is required, because only `ADMIN` may record `SCRAPER`-channel evidence.
The API rejects a lower-privileged caller that tries to claim the channel.

## Tests

```bash
uv run python -m pytest -q
uv run ruff check .
```

Parsing is covered against fixture HTML, so no test touches the live site. A markup change degrades
yield rather than producing wrong prices: a card that cannot be read is skipped, never guessed at.


---

## Catalogue collection

`avas-catalog` builds the construction-material **product** database: it crawls category trees,
follows pagination, reads product detail pages and files every product it finds under a normalised
construction taxonomy.

### The flow

```
site profile
      |
category discovery ------> construction filter (declines a category before fetching it)
      |
recursive category crawl (depth-limited)
      |
pagination
      |
product URL discovery
      |
product detail scraper
      |
validation (a page yielding only a name is skipped, never guessed at)
      |
normalisation (taxonomy, units, prices, images)
      |
de-duplication (fingerprint, within a run and across runs)
      |
raw + normalised on disk  ---->  POST /api/v1/admin/catalog/products
```

### What it collects

Every field the specification asks for, where the listing publishes it: name, category, subcategory,
brand, manufacturer, description, specifications, size, material, model/SKU, price, discount price,
unit, minimum order quantity, availability, seller, seller location, rating, review count, images,
product URL and whatever else the page exposed (kept as free-form attributes).

**Absent fields stay absent.** A collector that invented a brand or a unit to make a row acceptable
would be filing worse data than one that records the gap, so only four fields are required —
fingerprint, source site, URL and name. Price in particular is optional: a great many Indian
construction listings quote on enquiry, and a catalogue that only admitted priced rows would omit
most of the market.

### Raw and normalised, both

Each run writes `<output>/<run-id>/`:

| File | What it holds |
|---|---|
| `products.jsonl` | The normalised products, in the shape the platform stores |
| `raw.jsonl` | The collector's verbatim reading of each page |
| `failures.jsonl` | Every URL that could not be read, with its reason, so misses are retryable |
| `summary.json` | Counts per site and what the submission did |

`raw.jsonl` exists because a normaliser is only as good as today's rules. When a mapping turns out
wrong the raw rows can be replayed, whereas a run that only kept its own conclusions has to crawl
the source sites again for data already fetched once.

`seen-fingerprints.txt` sits beside the run directories and persists across runs, so a scheduled
crawl can tell "new" from "seen before" without asking the platform about every product it has ever
collected.

### De-duplication

A product's identity is a SHA-256 over its source site and canonical URL — tracking parameters and
fragments stripped, remaining query sorted. A SKU is used instead only when the site routes every
product through one handler and the URL carries no path of its own.

That identity is applied three times: within a listing page, across a run, and by the platform on
ingest. The third is what makes a weekly crawl idempotent — re-running updates rows and advances
`lastSeenAt` rather than adding a second copy of everything.

Where the same product is read twice — once from a listing card, once from its detail page — the
fuller reading wins. That is what makes reading cards safe: for an IndiaMART directory of forty
products it is one request instead of forty-one, without capping what the catalogue ends up holding.

### Adding a site

A new construction-material site is a `SiteProfile` in
[`sites/registry.py`](src/avas_scraper/catalog/sites/registry.py) and, normally, no new code:

```python
SiteProfile(
    key="example-store",
    name="Example construction store",
    base_url="https://example.com",
    start_urls=("https://example.com/collections/building-materials",),
    terms_reviewed=False,          # see below
    terms_note="",
    category_link_selectors=("nav a", ".category-list a"),
    product_link_selectors=(".product-card a",),
    product_url_pattern=r"/products?/",
    category_url_pattern=r"/(collections|category)/",
    max_depth=3,
    max_pages_per_category=25,
    max_products=5_000,
)
```

`GenericStructuredAdapter` drives it by reading the schema.org data the page already publishes about
itself — JSON-LD first, then microdata, then OpenGraph, then the page's own specification table.
That is both richer than anything scraped from visual markup and far more stable: a redesign changes
every CSS class on a page and usually leaves its JSON-LD untouched.

A site whose markup defeats that implements the `SiteAdapter` protocol instead and still reuses
crawling, pagination, taxonomy, de-duplication and submission.
[`sites/indiamart.py`](src/avas_scraper/catalog/sites/indiamart.py) is that case.

### Consent is separate from selection

**Every profile ships with `terms_reviewed=False`, and a run refuses to crawl a site that has not
been reviewed.** robots.txt governs what a crawler may *fetch*; it says nothing about whether
collecting a site's catalogue is permitted, and one is not evidence of the other. Naming a site to
crawl and confirming its terms are therefore two separate settings:

```bash
export AVAS_SCRAPER_CATALOG_SITES='["indiamart"]'
export AVAS_SCRAPER_CATALOG_TERMS_REVIEWED='["indiamart"]'   # "I have read their terms"
```

A site named in the first but not the second is skipped with a warning, not crawled. Nothing here
bypasses CAPTCHAs, authentication or any other access control, and no adapter can reach the network
except through the shared `Fetcher`.

### Usage

```bash
uv run avas-catalog --list-sites
uv run avas-catalog --dry-run                    # crawl and write to disk, post nothing
uv run avas-catalog --sites indiamart --max-products 200
uv run avas-catalog --no-details                 # listing pages only: fewer fields, far fewer requests
uv run avas-catalog                              # file products into the review queue
```

| Setting | Default | Purpose |
|---|---|---|
| `AVAS_SCRAPER_CATALOG_SITES` | every reviewed site | Which sites to crawl |
| `AVAS_SCRAPER_CATALOG_TERMS_REVIEWED` | `[]` | Sites whose terms the operator has confirmed |
| `AVAS_SCRAPER_CATALOG_MAX_DEPTH` | profile's own | How deep into the category tree |
| `AVAS_SCRAPER_CATALOG_MAX_PAGES_PER_CATEGORY` | profile's own | Pagination cap |
| `AVAS_SCRAPER_CATALOG_MAX_PRODUCTS_PER_SITE` | profile's own | Product budget per site |
| `AVAS_SCRAPER_CATALOG_FOLLOW_DETAIL_PAGES` | `true` | Follow product pages, or read listings only |
| `AVAS_SCRAPER_CATALOG_OUTPUT_DIR` | `./collected` | Where raw, normalised and failed rows are written |
| `AVAS_SCRAPER_CATALOG_BATCH_SIZE` | `100` | Products per ingest request (platform caps at 500) |

### Standalone SQLite database worker

`avas-product-db` is the configuration-driven path for sources that need a local, searchable
catalogue rather than immediate AVAS API submission. It uses a reviewed JSON source definition,
recursively discovers categories and products, and stores raw extraction snapshots separately from
normalised products and seller listings. SQLite also retains price/availability observations and a
durable failed-URL queue, so a later run can retry transient misses without hiding terminal access
restrictions.

Install the optional Scrapy transport and copy the deliberately disabled source template:

```bash
uv sync --extra product-db
cp examples/construction-source.example.json source.json
```

Set the real seed URLs, allowlisted domains and selectors, review that site's current terms and
public-page scope, then set `compliance.terms_reviewed` to `true`. No source is enabled on the
operator's behalf, and the worker does not solve or bypass authentication, CAPTCHAs or challenge
pages.

```bash
uv run avas-product-db validate-source --source source.json
uv run avas-product-db crawl --source source.json --database construction-products.sqlite3
uv run avas-product-db retry-failures --source source.json --database construction-products.sqlite3
uv run avas-product-db export --database construction-products.sqlite3 --format jsonl --output products.jsonl
```

The two catalogue commands serve different sinks: `avas-catalog` keeps the existing site profiles,
IndiaMART adapter and AVAS review-queue submission; `avas-product-db` provides a generic reviewed
source adapter with SQLite search, history and replay. Site-specific extraction belongs in its own
adapter while reusing the selected command's compliance, normalisation, identity and storage path.

### On the platform side

`POST /api/v1/admin/catalog/products` (needs `CATALOG_MANAGE`) upserts a batch by fingerprint into
`catalog_material_products`, keeping `firstSeenAt`, advancing `lastSeenAt` and leaving any
administrator decision alone. Products land `PENDING`.

`GET /api/v1/catalog/products` serves the **approved** catalogue, paginated and filterable by
category, source site, brand and free text. `GET /api/v1/catalog/categories` returns the taxonomy so
a UI need not hard-code it. The pending queue and the review decision live under
`/api/v1/admin/catalog/`.

The construction catalogue is a separate table from `catalog_products`, which is the commerce
catalogue of services AVAS itself sells. Keeping them apart is what stops a scraped brick from
appearing in a checkout basket.
