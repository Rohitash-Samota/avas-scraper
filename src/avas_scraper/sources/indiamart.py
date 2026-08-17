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

from ..catalogue import Material
from ..models import PriceObservation, normalise_rate, parse_price, parse_unit

log = logging.getLogger(__name__)

DEFAULT_URL = "https://dir.indiamart.com/jaipur/bricks.html"

_CARD_SELECTORS = ("article.template7-product-card", "div.card", "li.lst", "div.prd-lst-item")
# Matched on the class alone: the same card renders the name as a link when the listing has its own
# page and as a plain span when it does not.
_TITLE_SELECTORS = (".template7-product-name", "p.prd-name", "div.producttitle", "a.cardlinks", "h2")
# The whole meta block, not the price span inside it, because the rate and its unit sit in sibling
# spans ("₹ 7.80" then "/ Piece"). Reading the amount alone would lose the unit and fall back to the
# per-1000 default, which is a thousandfold error rather than a missing field.
_PRICE_SELECTORS = ("div.template7-card-meta", "p.price", "span.prc", "div.pric")
_SUPPLIER_SELECTORS = (".template7-seller-name", "div.companyname", "p.cmp-nam", "span.cmp")
_SPEC_SELECTORS = ("div.pdesc", "ul.pdesc", "p.desc")
_SPEC_LABELS = "dt.template7-isq-label"
_SPEC_VALUES = "dd.template7-isq-value"


class IndiaMartSource:
    """Collects listings for one material in one city from the IndiaMART directory."""

    name = "INDIAMART_DIRECTORY"

    def __init__(self, url: str = DEFAULT_URL, city: str = "Jaipur", category: str = "BRICK",
                 material: Material | None = None) -> None:
        self.url = url
        self.city = city
        self.material = material
        self.category = material.category if material else category

    def collect(self, fetcher, observed_on: date | None = None) -> list[PriceObservation]:
        response = fetcher.get(self.url)
        return self.parse(response.text, observed_on or date.today())

    def parse(self, html: str, observed_on: date) -> list[PriceObservation]:
        tree = HTMLParser(html)
        observations: list[PriceObservation] = []
        seen: set[tuple[str, str]] = set()
        listed_default = self.material.listed_unit if self.material else "1000_NOS"
        target_unit = self.material.unit if self.material else None
        item_type = self.material.item_type if self.material else "MATERIAL"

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

            listed_unit = parse_unit(price_text, default=listed_default)
            unit, unit_price = listed_unit, price
            if target_unit:
                restated = normalise_rate(price, listed_unit, target_unit)
                if restated is None:
                    # The listing is priced per something the takeoff does not measure in. Leaving
                    # it out beats filing a row no estimate can ever match.
                    log.debug("skipping %r: %s cannot be restated as %s", title, listed_unit, target_unit)
                    continue
                unit, unit_price = target_unit, restated

            try:
                observations.append(PriceObservation(
                    item_name=title[:160],
                    category=self.category,
                    city=self.city,
                    unit=unit,
                    unit_price=unit_price,
                    observed_on=observed_on,
                    supplier_name=supplier[:160] if supplier else None,
                    specification=_specification(card, price_text, listed_unit, unit),
                    source=self.name,
                    source_url=self.url,
                    item_type=item_type,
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


def _specification(card: Node, price_text: str, listed_unit: str, unit: str) -> str | None:
    """Reads the card's attribute list, which the site renders as label/value pairs.

    The pairs are rejoined explicitly because the list's raw text runs each label into its value
    ("Brick Size9x4x3 inch"), and the reviewer deciding on this row has to read it.

    The listing's own wording is appended whenever the rate had to be restated in another unit, so
    the reviewer approving a ₹7.20 brick can see it was advertised at ₹7,200 per thousand rather
    than having to take the arithmetic on trust.
    """
    labels = [node.text(strip=True) for node in card.css(_SPEC_LABELS)]
    values = [node.text(strip=True) for node in card.css(_SPEC_VALUES)]
    pairs = [f"{label}: {value}" for label, value in zip(labels, values, strict=False) if label and value]
    detail = "; ".join(pairs) if pairs else (_first_text(card, _SPEC_SELECTORS) or "")
    if listed_unit != unit:
        restated = f"Listed as {price_text.strip()}; restated per {unit}"
        detail = f"{detail}; {restated}" if detail else restated
    return detail[:1000] or None


def _first_text(node: Node, selectors: tuple[str, ...]) -> str | None:
    for selector in selectors:
        match = node.css_first(selector)
        if match is not None:
            text = match.text(strip=True)
            if text:
                return " ".join(text.split())
    return None
