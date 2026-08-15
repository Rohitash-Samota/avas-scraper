"""Google Programmable Search (Custom Search JSON API).

Uses the official keyed API rather than scraping google.com result pages. Scraping SERPs breaks
Google's terms and reliably ends in CAPTCHAs from a server IP, so it would not survive contact with
production even setting the terms aside.

Search snippets are the weakest evidence AVAS accepts: a number next to a product name on an
unknown page. They exist to surface *candidates* for an administrator to chase, which is why every
row carries the page it came from and none of them can price anything unaided.
"""

from __future__ import annotations

import logging
from datetime import date

from ..models import PriceObservation, parse_price, parse_unit

log = logging.getLogger(__name__)

ENDPOINT = "https://www.googleapis.com/customsearch/v1"


class GoogleSearchSource:
    """Finds candidate published rates for one material in one city."""

    name = "GOOGLE_PROGRAMMABLE_SEARCH"

    def __init__(self, api_key: str, cse_id: str, query: str, city: str,
                 category: str, unit_default: str = "1000_NOS", results: int = 10) -> None:
        self.api_key = api_key
        self.cse_id = cse_id
        self.query = query
        self.city = city
        self.category = category
        self.unit_default = unit_default
        self.results = min(max(results, 1), 10)

    def collect(self, fetcher, observed_on: date | None = None) -> list[PriceObservation]:
        response = fetcher.get(ENDPOINT, params={
            "key": self.api_key,
            "cx": self.cse_id,
            "q": self.query,
            "num": self.results,
            "gl": "in",
            "hl": "en",
        })
        return self.parse(response.json(), observed_on or date.today())

    def parse(self, payload: dict, observed_on: date) -> list[PriceObservation]:
        observations: list[PriceObservation] = []
        for item in payload.get("items", []) or []:
            snippet = " ".join(filter(None, (item.get("title"), item.get("snippet"))))
            price = parse_price(snippet)
            if price is None:
                continue
            link = item.get("link") or ""
            if not link:
                continue
            try:
                observations.append(PriceObservation(
                    item_name=(item.get("title") or self.query)[:160],
                    category=self.category,
                    city=self.city,
                    unit=parse_unit(snippet, default=self.unit_default),
                    unit_price=price,
                    observed_on=observed_on,
                    supplier_name=(item.get("displayLink") or None),
                    specification=(item.get("snippet") or None),
                    source=self.name,
                    source_url=link[:1000],
                ))
            except ValueError as error:
                log.debug("skipping unusable search result %r: %s", item.get("link"), error)
        return observations
