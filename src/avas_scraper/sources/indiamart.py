"""IndiaMART directory listings.

Reads the public Jaipur bricks directory and normalises each supplier card into a
:class:`PriceObservation`. Listings are headline asking rates, so every row lands in the AVAS review
queue on the SCRAPER channel rather than pricing anything directly.

The site's markup is not a contract. Selectors are ordered fallbacks and a card that cannot be read
is skipped rather than guessed at, so a layout change degrades the yield instead of silently
producing wrong prices.
"""

from __future__ import annotations

import logging
from datetime import date

from selectolax.parser import HTMLParser, Node

from ..models import PriceObservation, parse_price, parse_unit

log = logging.getLogger(__name__)

DEFAULT_URL = "https://dir.indiamart.com/jaipur/bricks.html"

_CARD_SELECTORS = ("div.card", "li.lst", "div.prd-lst-item")
_TITLE_SELECTORS = ("p.prd-name", "div.producttitle", "a.cardlinks", "h2")
_PRICE_SELECTORS = ("p.price", "span.prc", "div.pric")
_SUPPLIER_SELECTORS = ("div.companyname", "p.cmp-nam", "span.cmp")
_SPEC_SELECTORS = ("div.pdesc", "ul.pdesc", "p.desc")


class IndiaMartSource:
    """Collects brick prices for one city from the IndiaMART directory."""

    name = "INDIAMART_DIRECTORY"

    def __init__(self, url: str = DEFAULT_URL, city: str = "Jaipur", category: str = "BRICK") -> None:
        self.url = url
        self.city = city
        self.category = category

    def collect(self, fetcher, observed_on: date | None = None) -> list[PriceObservation]:
        response = fetcher.get(self.url)
        return self.parse(response.text, observed_on or date.today())

    def parse(self, html: str, observed_on: date) -> list[PriceObservation]:
        tree = HTMLParser(html)
        observations: list[PriceObservation] = []
        seen: set[tuple[str, str]] = set()

        for card in self._cards(tree):
            title = _first_text(card, _TITLE_SELECTORS)
            price_text = _first_text(card, _PRICE_SELECTORS)
            if not title or not price_text:
                continue
            price = parse_price(price_text)
            if price is None:
                continue
            supplier = _first_text(card, _SUPPLIER_SELECTORS)
            # One supplier can list the same product twice across the page.
            key = (title.lower(), (supplier or "").lower())
            if key in seen:
                continue
            seen.add(key)

            try:
                observations.append(PriceObservation(
                    item_name=title[:160],
                    category=self.category,
                    city=self.city,
                    unit=parse_unit(price_text, default="1000_NOS"),
                    unit_price=price,
                    observed_on=observed_on,
                    supplier_name=supplier[:160] if supplier else None,
                    specification=(_first_text(card, _SPEC_SELECTORS) or None),
                    source=self.name,
                    source_url=self.url,
                ))
            except ValueError as error:
                log.debug("skipping unusable IndiaMART card %r: %s", title, error)
        return observations

    def _cards(self, tree: HTMLParser) -> list[Node]:
        for selector in _CARD_SELECTORS:
            found = tree.css(selector)
            if found:
                return found
        return []


def _first_text(node: Node, selectors: tuple[str, ...]) -> str | None:
    for selector in selectors:
        match = node.css_first(selector)
        if match is not None:
            text = match.text(strip=True)
            if text:
                return " ".join(text.split())
    return None
