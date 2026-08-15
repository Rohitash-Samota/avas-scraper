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

## Sources

| Source | Mechanism |
|---|---|
| IndiaMART directory | Reads the public Jaipur bricks directory at `https://dir.indiamart.com/jaipur/bricks.html` |
| Google | **Programmable Search JSON API** (official, keyed). SERP pages are never scraped |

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
