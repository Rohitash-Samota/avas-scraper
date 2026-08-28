"""A site scraper driven entirely by a :class:`SiteProfile`.

This is the path a new construction-material site should take. It reads the schema.org data the
page already publishes about itself, which is both richer than anything scraped from the visual
markup and far more stable — a redesign changes every CSS class on a page and usually leaves its
JSON-LD untouched.

Where a page publishes no structured data the adapter falls back through microdata, OpenGraph and
finally the page's own specification table. Each fallback is thinner than the last, and a page that
yields nothing but a title is skipped rather than filed as a product with one field.
"""

from __future__ import annotations

import logging
from decimal import Decimal
from urllib.parse import urljoin, urlparse

from selectolax.parser import HTMLParser

from .. import structured
from ..product import (
    NormalisedProduct,
    absolute_images,
    canonical_url,
    fingerprint,
    parse_minimum_order,
    parse_money,
    parse_price_unit,
    parse_quantity,
    parse_rating,
    parse_review_count,
)
from ..site import CategoryPage, SiteProfile
from ..taxonomy import classify

log = logging.getLogger(__name__)

#: A product page has to yield more than a name to be worth storing. Name plus a price, or name
#: plus any two other facts, is the floor: below that the row describes nothing a buyer could act
#: on and only makes the catalogue harder to search.
_MINIMUM_FACTS = 2


class GenericStructuredAdapter:
    """Reads any site that publishes schema.org product data, from a profile alone."""

    def __init__(self, profile: SiteProfile) -> None:
        self.profile = profile

    # --- discovery ------------------------------------------------------------------------

    def seed_categories(self) -> list[CategoryPage]:
        return [CategoryPage(url=url, path=(), depth=0) for url in self.profile.start_urls]

    def category_links(self, html: str, page: CategoryPage) -> list[tuple[str, str | None]]:
        tree = HTMLParser(html)
        found: list[tuple[str, str | None]] = []
        seen: set[str] = set()
        for selector in self.profile.category_link_selectors:
            for node in tree.css(selector):
                href = node.attributes.get("href")
                if not href:
                    continue
                url = self._absolute(href, page.url)
                if url is None or url in seen:
                    continue
                if self.profile.matches_product(url):
                    continue
                if self.profile.category_url_pattern and not self.profile.matches_category(url):
                    continue
                seen.add(url)
                label = node.text(strip=True) or node.attributes.get("title")
                found.append((url, " ".join(label.split())[:160] if label else None))
        return found

    def product_links(self, html: str, page: CategoryPage) -> list[str]:
        tree = HTMLParser(html)
        found: list[str] = []
        seen: set[str] = set()

        selectors = self.profile.product_link_selectors or ("a[href]",)
        for selector in selectors:
            for node in tree.css(selector):
                href = node.attributes.get("href")
                if not href:
                    continue
                url = self._absolute(href, page.url)
                if url is None or url in seen:
                    continue
                # With an explicit selector the site has already said these are products. Without
                # one, only the URL shape can distinguish a product from a footer link.
                if not self.profile.product_link_selectors and not self.profile.matches_product(url):
                    continue
                seen.add(url)
                found.append(url)
            if found and self.profile.product_link_selectors:
                break
        return found

    def next_page(self, html: str, page_url: str) -> str | None:
        tree = HTMLParser(html)
        for selector in self.profile.next_page_selectors:
            node = tree.css_first(selector)
            if node is None:
                continue
            href = node.attributes.get("href")
            if not href:
                continue
            url = self._absolute(href, page_url)
            # A "next" that points at the current page is how several paginators render the last
            # page. Following it is an infinite crawl of one page.
            if url and url != canonical_url(page_url):
                return url
        return None

    # --- detail ---------------------------------------------------------------------------

    def parse_product(self, html: str, product_url: str, page: CategoryPage) -> NormalisedProduct | None:
        tree = HTMLParser(html)
        node = structured.find_product(tree)
        micro = structured.microdata_product(tree)
        graph = structured.open_graph(tree)
        offers = structured.offers(node)
        offer = offers[0] if offers else {}
        rating_node = node.get("aggregateRating") if isinstance(node, dict) else None
        rating_node = rating_node if isinstance(rating_node, dict) else {}

        name = (structured.text(node, "name")
                or micro.get("name")
                or graph.get("og:title")
                or _first_text(tree, ("h1", '[itemprop="name"]', ".product-title")))
        if not name:
            log.debug("no product name on %s; skipping", product_url)
            return None

        trail = structured.breadcrumbs(tree) or list(page.path)
        category_path = " > ".join(part for part in trail if part) or None

        description = (structured.text(node, "description")
                       or micro.get("description")
                       or graph.get("og:description"))

        specifications = structured.additional_properties(node)
        if not specifications:
            specifications = structured.specification_table(tree, self.profile.specification_selectors)

        price = _money(offer.get("price") or offer.get("lowPrice")) or parse_money(
            graph.get("product:price:amount") or micro.get("price"))
        list_price = _money(offer.get("highPrice")) or parse_money(
            _first_text(tree, (".mrp", ".strike", "del", "s")))
        price, discount = _price_pair(price, list_price)

        unit = (structured.text(offer, "unitText")
                or specifications.get("Unit")
                or parse_price_unit(_first_text(tree, (".price", '[itemprop="price"]'))))

        # A specification row labelled "Minimum Order Quantity" has already had the prefix stripped
        # by the table, so its value is read as a bare quantity. Free text still needs the prefix:
        # any number in a description is not an order constraint.
        moq_quantity, moq_unit = parse_quantity(specifications.get("Minimum Order Quantity"))
        if moq_quantity is None:
            moq_quantity, moq_unit = parse_minimum_order(
                _first_text(tree, (".moq", ".min-order")) or description)
        if moq_quantity is None:
            moq_quantity = _decimal(offer.get("eligibleQuantity", {}).get("minValue")
                                    if isinstance(offer.get("eligibleQuantity"), dict) else None)

        seller = (structured.text(offer, "seller")
                  or _first_text(tree, self.profile.seller_selectors)
                  or structured.text(node, "manufacturer"))
        location = _first_text(tree, self.profile.location_selectors)

        classification = classify(category_path, name, description)
        if not classification.construction:
            log.debug("%s is not a construction product (%s); skipping",
                      product_url, classification.matched)
            return None

        canonical = canonical_url(product_url)
        sku = structured.text(node, "sku") or micro.get("sku")
        raw = {
            "jsonld": node or {},
            "microdata": micro,
            "opengraph": graph,
            "breadcrumbs": trail,
            "specification_table": specifications,
        }

        product = NormalisedProduct(
            fingerprint=fingerprint(self.profile.key, canonical, sku),
            source_site=self.profile.key,
            product_url=canonical[:1000],
            name=" ".join(name.split())[:300],
            category=classification.category,
            subcategory=classification.subcategory,
            source_category_path=category_path[:500] if category_path else None,
            source_product_id=(sku or structured.text(node, "productID", "@id"))[:120] if (
                sku or structured.text(node, "productID", "@id")) else None,
            brand=_clip(structured.text(node, "brand") or micro.get("brand"), 160),
            manufacturer=_clip(structured.text(node, "manufacturer"), 200),
            model_code=_clip(structured.text(node, "mpn", "model") or micro.get("mpn"), 120),
            sku=_clip(sku, 120),
            description=_clip(description, 8_000),
            size=_clip(specifications.get("Size") or specifications.get("Dimensions")
                       or structured.text(node, "size"), 200),
            material_composition=_clip(specifications.get("Material")
                                       or structured.text(node, "material"), 200),
            specifications=specifications,
            attributes=_attributes(graph, micro, self.profile.defaults),
            price=price,
            discount_price=discount,
            currency=(structured.text(offer, "priceCurrency") or "INR")[:3],
            unit=_clip(unit, 40),
            minimum_order_quantity=moq_quantity,
            minimum_order_unit=moq_unit,
            availability=_clip(structured.text(offer, "availability") or micro.get("availability"), 60),
            seller_name=_clip(seller, 200),
            seller_location=_clip(location, 200),
            seller_city=_clip(self.profile.defaults.get("city"), 120),
            seller_state=_clip(self.profile.defaults.get("state"), 120),
            rating=parse_rating(structured.text(rating_node, "ratingValue")),
            review_count=parse_review_count(
                structured.text(rating_node, "reviewCount", "ratingCount")),
            image_urls=absolute_images(structured.images(node, tree), product_url),
            raw=raw,
        )
        if product.fact_count() < _MINIMUM_FACTS:
            log.debug("%s yielded only a name; skipping", product_url)
            return None
        return product

    # --- helpers --------------------------------------------------------------------------

    def _absolute(self, href: str, base: str) -> str | None:
        """An absolute, same-site URL, or ``None`` when the link leaves the site or is unusable.

        Staying on the site is not politeness alone — a crawl that follows outbound links stops
        being a scrape of one site with known terms and becomes an open-ended crawl of the web.
        """
        href = href.strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:", "data:")):
            return None
        url = canonical_url(urljoin(base, href))
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"}:
            return None
        if _host(parsed.netloc) != _host(urlparse(self.profile.base_url).netloc):
            return None
        if self.profile.is_excluded(url):
            return None
        return url


def _host(netloc: str) -> str:
    return netloc.lower().removeprefix("www.").split(":")[0]


def _first_text(tree: HTMLParser, selectors: tuple[str, ...]) -> str | None:
    for selector in selectors:
        node = tree.css_first(selector)
        if node is not None:
            text = node.text(strip=True)
            if text:
                return " ".join(text.split())
    return None


def _money(value: object) -> Decimal | None:
    if value is None:
        return None
    return parse_money(str(value))


def _decimal(value: object) -> Decimal | None:
    if value is None:
        return None
    try:
        found = Decimal(str(value))
    except (ValueError, ArithmeticError):
        return None
    return found if found > 0 else None


def _price_pair(price: Decimal | None, list_price: Decimal | None) -> tuple[Decimal | None, Decimal | None]:
    """Sorts a selling price and a struck-through price into the right two fields.

    Sites are inconsistent about which of the pair they render first, so the larger is treated as
    the list price and the smaller as what is actually charged. When they are equal there is no
    discount, whatever the strike-through markup implies.
    """
    if price is None:
        return list_price, None
    if list_price is None or list_price <= price:
        return price, None
    return list_price, price


def _attributes(graph: dict[str, str], micro: dict[str, str], defaults: dict[str, str]) -> dict[str, str]:
    """Whatever the page exposed that has no column of its own.

    Kept because the specification asks for "additional attributes available on the website", and
    because the fields worth promoting to columns later are only discoverable from what turns up
    here first.
    """
    attributes: dict[str, str] = {}
    for key, value in defaults.items():
        attributes[f"default:{key}"] = str(value)[:500]
    for key, value in graph.items():
        if key in {"og:title", "og:description", "og:image"}:
            continue
        attributes[key[:120]] = str(value)[:500]
    for key, value in micro.items():
        if key in {"name", "description", "price", "sku", "brand", "availability", "mpn"}:
            continue
        attributes[f"itemprop:{key}"[:120]] = str(value)[:500]
    return attributes


def _clip(value: str | None, maximum: int) -> str | None:
    if value is None:
        return None
    collapsed = " ".join(str(value).split())
    return collapsed[:maximum] or None
