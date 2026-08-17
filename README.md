# avas-scraper

Collects construction material price observations and files them into the AVAS review queue.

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
