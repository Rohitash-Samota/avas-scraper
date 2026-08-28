"""IndiaMART, whose directory cards already carry most of a product.

Unlike a retail storefront, an IndiaMART directory page is not a thin index over detail pages: each
card already publishes the product name, the rate and its unit, the seller, the seller's city and a
label/value specification block. Reading products from the listing therefore collects the same
information at a fraction of the request count — for a directory of forty products that is one
request instead of forty-one, which is the difference between a considerate crawl and an
inconsiderate one.

Detail pages are followed only for cards that a rate could not be read from, so the extra requests
buy something.

The site's markup is not a contract. Selectors are ordered fallbacks and a card that cannot be read
is skipped, so a redesign degrades the yield instead of silently producing wrong products.
"""

from __future__ import annotations

import logging

from selectolax.parser import HTMLParser, Node

from ..product import (
    NormalisedProduct,
    absolute_images,
    canonical_url,
    fingerprint,
    parse_minimum_order,
    parse_money,
    parse_price_unit,
    parse_quantity,
)
from ..site import CategoryPage, SiteProfile
from ..taxonomy import classify
from .generic import GenericStructuredAdapter

log = logging.getLogger(__name__)

_CARD_SELECTORS = ("article.template7-product-card", "div.card", "li.lst", "div.prd-lst-item")
_TITLE_SELECTORS = (".template7-product-name", "p.prd-name", "div.producttitle", "a.cardlinks", "h2")
# The meta block, not the price span inside it: the rate and its unit sit in sibling spans
# ("₹ 7.80" then "/ Piece"), and reading the amount alone loses the unit entirely.
_PRICE_SELECTORS = ("div.template7-card-meta", "p.price", "span.prc", "div.pric")
_SELLER_SELECTORS = (".template7-seller-name", "div.companyname", "p.cmp-nam", "span.cmp")
_LOCATION_SELECTORS = (".template7-seller-location", "span.clg", "div.newLocationUi", "p.cityName")
_LINK_SELECTORS = ("a.cardlinks", ".template7-product-name a", "h2 a", "a[href*='proddetail']")
_SPEC_LABELS = "dt.template7-isq-label"
_SPEC_VALUES = "dd.template7-isq-value"
_IMAGE_SELECTORS = ("img.productImg", ".template7-product-image img", "img")


class IndiaMartCatalogAdapter(GenericStructuredAdapter):
    """Collects IndiaMART products from directory cards, falling back to detail pages."""

    def __init__(self, profile: SiteProfile) -> None:
        super().__init__(profile)

    def listing_products(self, html: str, page: CategoryPage) -> list[NormalisedProduct]:
        """Every product the listing page describes well enough to store."""
        tree = HTMLParser(html)
        products: list[NormalisedProduct] = []
        seen: set[str] = set()
        category_path = " > ".join(part for part in page.path if part) or None

        for card in _cards(tree):
            title = _first_text(card, _TITLE_SELECTORS)
            if not title:
                continue
            url = _card_url(card, page.url)
            if url is None:
                # Without a URL there is no stable identity, and a fingerprint over the title alone
                # would merge every seller's "Red Clay Bricks" into one row.
                continue
            if url in seen:
                continue
            seen.add(url)

            price_text = _first_text(card, _PRICE_SELECTORS)
            price = parse_money(price_text)
            specifications = _card_specifications(card)
            seller = _first_text(card, _SELLER_SELECTORS)
            location = _first_text(card, _LOCATION_SELECTORS)
            classification = classify(category_path, title, price_text)
            if not classification.construction:
                continue

            moq_quantity, moq_unit = parse_quantity(
                specifications.get("Minimum Order Quantity"))
            if moq_quantity is None:
                moq_quantity, moq_unit = parse_minimum_order(price_text)

            products.append(NormalisedProduct(
                fingerprint=fingerprint(self.profile.key, url),
                source_site=self.profile.key,
                product_url=url[:1000],
                name=" ".join(title.split())[:300],
                category=classification.category,
                subcategory=classification.subcategory,
                source_category_path=category_path[:500] if category_path else None,
                brand=_clip(specifications.get("Brand"), 160),
                description=_clip(_first_text(card, ("div.pdesc", "ul.pdesc", "p.desc")), 8_000),
                size=_clip(specifications.get("Size") or specifications.get("Brick Size"), 200),
                material_composition=_clip(specifications.get("Material"), 200),
                specifications=specifications,
                price=price,
                unit=_clip(parse_price_unit(price_text), 40),
                minimum_order_quantity=moq_quantity,
                minimum_order_unit=moq_unit,
                seller_name=_clip(seller, 200),
                seller_location=_clip(location, 200),
                seller_city=_clip(self.profile.defaults.get("city"), 120),
                seller_state=_clip(self.profile.defaults.get("state"), 120),
                image_urls=absolute_images(_card_images(card), page.url),
                raw={
                    "card_title": title,
                    "card_price": price_text,
                    "card_seller": seller,
                    "card_location": location,
                    "card_specifications": specifications,
                    "listing_url": page.url,
                },
            ))
        return products

    def needs_detail(self, product: NormalisedProduct) -> bool:
        """Whether following this card's detail page would add anything.

        A card that already gave a rate has told us what the detail page would: spending a request
        on it costs the site bandwidth and buys nothing.
        """
        return product.price is None


def _cards(tree: HTMLParser) -> list[Node]:
    for selector in _CARD_SELECTORS:
        found = tree.css(selector)
        if found:
            return found
    return []


def _card_url(card: Node, base: str) -> str | None:
    for selector in _LINK_SELECTORS:
        node = card.css_first(selector)
        if node is None:
            continue
        href = node.attributes.get("href")
        if href and not href.strip().startswith(("#", "javascript:")):
            return canonical_url(href, base)
    return None


def _card_specifications(card: Node) -> dict[str, str]:
    """The card's label/value block, rejoined explicitly.

    The list's raw text runs each label into its value ("Brick Size9x4x3 inch"), so reading the
    block as one string produces specifications no one can search on.
    """
    labels = [node.text(strip=True) for node in card.css(_SPEC_LABELS)]
    values = [node.text(strip=True) for node in card.css(_SPEC_VALUES)]
    pairs: dict[str, str] = {}
    for label, value in zip(labels, values, strict=False):
        key = " ".join(label.split()).strip(" :")
        text = " ".join(value.split())
        if key and text:
            pairs[key[:120]] = text[:500]
    return pairs


def _card_images(card: Node) -> list[str]:
    found: list[str] = []
    for selector in _IMAGE_SELECTORS:
        for node in card.css(selector):
            # Listing grids lazy-load, so the real URL is in a data attribute and src is a spacer.
            for attribute in ("data-src", "data-original", "src"):
                value = node.attributes.get(attribute)
                if value and not value.startswith("data:"):
                    found.append(value)
                    break
        if found:
            break
    return found


def _first_text(node: Node, selectors: tuple[str, ...]) -> str | None:
    for selector in selectors:
        match = node.css_first(selector)
        if match is not None:
            text = match.text(strip=True)
            if text:
                return " ".join(text.split())
    return None


def _clip(value: str | None, maximum: int) -> str | None:
    if value is None:
        return None
    collapsed = " ".join(str(value).split())
    return collapsed[:maximum] or None
