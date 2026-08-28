"""Shared extraction adapter used by configured and code-defined website spiders."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin, urlsplit

from parsel import Selector, SelectorList
from scrapy.http import HtmlResponse

from .config import FieldSelector, SourceConfig, SpecificationSelector

_SPACE = re.compile(r"\s+")
_TECHNICAL_KEYS = re.compile(
    r"\b(?:grade|standard|strength|density|voltage|watt(?:age)?|current|frequency|pressure|"
    r"temperature|tolerance|load|capacity|composition|finish|thickness|diameter|rating)\b",
    re.IGNORECASE,
)

_DEFAULT_FIELDS: dict[str, tuple[FieldSelector, ...]] = {
    "name": (
        FieldSelector(query="h1::text"),
        FieldSelector(query='meta[property="og:title"]::attr(content)'),
    ),
    "description": (
        FieldSelector(query='meta[name="description"]::attr(content)'),
        FieldSelector(query='meta[property="og:description"]::attr(content)'),
    ),
    "brand": (FieldSelector(query='[itemprop="brand"]::attr(content)'),),
    "sku": (FieldSelector(query='[itemprop="sku"]::attr(content)'),),
    "price": (FieldSelector(query='[itemprop="price"]::attr(content)'),),
    "currency": (FieldSelector(query='[itemprop="priceCurrency"]::attr(content)'),),
    "availability": (FieldSelector(query='[itemprop="availability"]::attr(content)'),),
    "rating": (FieldSelector(query='[itemprop="ratingValue"]::attr(content)'),),
    "review_count": (FieldSelector(query='[itemprop="reviewCount"]::attr(content)'),),
    "images": (
        FieldSelector(query='meta[property="og:image"]::attr(content)', multiple=True),
        FieldSelector(query='[itemprop="image"]::attr(src)', multiple=True),
    ),
}

_RAW_FIELDS = {
    "name",
    "brand",
    "manufacturer",
    "description",
    "size",
    "dimensions",
    "material",
    "model",
    "sku",
    "product_code",
    "price",
    "discount_price",
    "currency",
    "unit_of_measurement",
    "minimum_order_quantity",
    "availability",
    "seller",
    "supplier_location",
    "rating",
    "review_count",
    "images",
    "manufacturer_details",
}


def clean_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (dict, list)):
        return None
    text = _SPACE.sub(" ", str(value)).strip()
    return text or None


def _type_names(value: Any) -> set[str]:
    values = value if isinstance(value, list) else [value]
    return {str(item).rsplit("/", 1)[-1].casefold() for item in values if item is not None}


def _json_nodes(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, dict):
        yield value
        for nested in value.values():
            yield from _json_nodes(nested)
    elif isinstance(value, list):
        for nested in value:
            yield from _json_nodes(nested)


def _name(value: Any) -> str | None:
    if isinstance(value, dict):
        return clean_text(value.get("name") or value.get("legalName") or value.get("@id"))
    if isinstance(value, list):
        return next((candidate for item in value if (candidate := _name(item))), None)
    return clean_text(value)


def _address(value: Any) -> str | None:
    if not isinstance(value, dict):
        return clean_text(value)
    pieces = [
        value.get("streetAddress"),
        value.get("addressLocality"),
        value.get("addressRegion"),
        value.get("postalCode"),
        value.get("addressCountry"),
    ]
    return clean_text(", ".join(str(piece) for piece in pieces if piece))


def _first_mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, list):
        return next((item for item in value if isinstance(item, dict)), {})
    return {}


@dataclass(frozen=True)
class DiscoveredLink:
    url: str
    label: str = ""


@dataclass
class Discovery:
    categories: list[DiscoveredLink] = field(default_factory=list)
    products: list[DiscoveredLink] = field(default_factory=list)
    pagination: list[DiscoveredLink] = field(default_factory=list)


class GenericSiteAdapter:
    """Schema.org-first parser with selectors supplied by one reviewed source configuration."""

    def __init__(self, config: SourceConfig):
        self.config = config

    @staticmethod
    def _select(base: Selector | HtmlResponse, query: str) -> SelectorList[Selector]:
        if query.startswith("xpath:"):
            return base.xpath(query.removeprefix("xpath:"))
        if query.startswith("css:"):
            query = query.removeprefix("css:")
        return base.css(query)

    @classmethod
    def _selector_values(cls, base: Selector | HtmlResponse, rule: FieldSelector) -> list[str]:
        selected = cls._select(base, rule.query)
        values: list[str] = []
        for node in selected:
            value = node.get()
            if value and value.lstrip().startswith("<"):
                value = node.xpath("string(.)").get()
            cleaned = clean_text(value)
            if cleaned:
                values.append(cleaned)
        return values

    @classmethod
    def _field(cls, response: HtmlResponse, rules: Iterable[FieldSelector]) -> str | list[str] | None:
        for rule in rules:
            values = cls._selector_values(response, rule)
            if not values:
                continue
            if rule.multiple:
                return list(dict.fromkeys(values))
            return clean_text(rule.join_with.join(values))
        return None

    @classmethod
    def _links(cls, response: HtmlResponse, queries: Iterable[str]) -> list[DiscoveredLink]:
        links: list[DiscoveredLink] = []
        seen: set[str] = set()
        for query in queries:
            for node in cls._select(response, query):
                href = node.attrib.get("href")
                if href is None:
                    candidate = clean_text(node.get())
                    href = candidate if candidate and not candidate.startswith("<") else None
                if not href:
                    continue
                absolute = urljoin(response.url, href)
                if absolute in seen:
                    continue
                seen.add(absolute)
                label = clean_text(" ".join(node.xpath(".//text()").getall())) or ""
                links.append(DiscoveredLink(url=absolute, label=label))
        return links

    def discover(self, response: HtmlResponse) -> Discovery:
        selectors = self.config.selectors
        categories = self._links(response, selectors.category_links)
        products = self._links(response, selectors.product_links)
        pagination_queries = [*selectors.pagination_links, 'link[rel~="next"]', 'a[rel~="next"]']
        pagination = self._links(response, pagination_queries)

        product_urls = {link.url for link in products}
        category_urls = {link.url for link in categories}
        pagination = [
            link for link in pagination if link.url not in product_urls and link.url not in category_urls
        ]
        return Discovery(categories=categories, products=products, pagination=pagination)

    def breadcrumbs(self, response: HtmlResponse) -> list[str]:
        values: list[str] = []
        for query in self.config.selectors.breadcrumbs:
            for node in self._select(response, query):
                value = node.get()
                if value and value.lstrip().startswith("<"):
                    value = node.xpath("string(.)").get()
                if cleaned := clean_text(value):
                    values.append(cleaned)
        return list(dict.fromkeys(values))

    @staticmethod
    def json_ld(response: HtmlResponse) -> tuple[list[Any], dict[str, Any]]:
        documents: list[Any] = []
        products: list[dict[str, Any]] = []
        for text in response.css('script[type="application/ld+json"]::text').getall():
            try:
                document = json.loads(text)
            except (TypeError, json.JSONDecodeError):
                continue
            documents.append(document)
            products.extend(
                node for node in _json_nodes(document) if "product" in _type_names(node.get("@type"))
            )
        if not products:
            return documents, {}
        response_url = response.url.split("#", 1)[0]
        best = max(
            products,
            key=lambda product: (
                str(product.get("url", "")).split("#", 1)[0] == response_url,
                bool(product.get("offers")),
                len(product),
            ),
        )
        return documents, best

    @staticmethod
    def _json_ld_fields(product: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        if not product:
            return {}, {}
        offer = _first_mapping(product.get("offers"))
        rating = _first_mapping(product.get("aggregateRating"))
        seller = offer.get("seller") or product.get("seller")
        seller_mapping = _first_mapping(seller)
        price_specifications = offer.get("priceSpecification")
        price_specification = _first_mapping(price_specifications)

        images = product.get("image")
        if isinstance(images, dict):
            images = images.get("url") or images.get("contentUrl")
        if not isinstance(images, list):
            images = [images] if images else []
        normalized_images = [
            item.get("url") or item.get("contentUrl") if isinstance(item, dict) else item
            for item in images
        ]

        category = product.get("category")
        category_path = category if isinstance(category, list) else [category] if category else []
        current_price = offer.get("price") or offer.get("lowPrice") or price_specification.get("price")
        fields: dict[str, Any] = {
            "name": product.get("name"),
            "description": product.get("description"),
            "brand": _name(product.get("brand")),
            "manufacturer": _name(product.get("manufacturer")),
            "material": product.get("material"),
            "model": product.get("model"),
            "sku": product.get("sku"),
            "product_code": product.get("productID") or product.get("mpn"),
            "price": current_price,
            "currency": offer.get("priceCurrency") or price_specification.get("priceCurrency"),
            "availability": offer.get("availability"),
            "seller": _name(seller),
            "supplier_location": _address(seller_mapping.get("address")),
            "rating": rating.get("ratingValue"),
            "review_count": rating.get("reviewCount") or rating.get("ratingCount"),
            "images": [item for item in normalized_images if item],
            "manufacturer_details": _name(product.get("manufacturer")),
            "source_category_path": [item for item in category_path if clean_text(item)],
        }
        additional: dict[str, Any] = {}
        properties = product.get("additionalProperty")
        if isinstance(properties, dict):
            properties = [properties]
        if isinstance(properties, list):
            for item in properties:
                if not isinstance(item, dict):
                    continue
                key = clean_text(item.get("name") or item.get("propertyID"))
                value = clean_text(item.get("value") or item.get("valueReference"))
                if key and value:
                    additional[key] = value
        return {key: value for key, value in fields.items() if value not in (None, "", [])}, additional

    @classmethod
    def _specification_pairs(
        cls,
        response: HtmlResponse,
        rule: SpecificationSelector,
    ) -> list[tuple[str, str]]:
        pairs: list[tuple[str, str]] = []
        for row in cls._select(response, rule.row):
            names = cls._selector_values(row, FieldSelector(query=rule.name, multiple=True))
            values = cls._selector_values(row, FieldSelector(query=rule.value, multiple=True))
            if names and values:
                pairs.append((names[0], " ".join(values)))
        return pairs

    @classmethod
    def _automatic_specifications(cls, response: HtmlResponse) -> list[tuple[str, str]]:
        pairs: list[tuple[str, str]] = []
        for row in response.css("table tr"):
            cells = row.css("th, td")
            if len(cells) < 2:
                continue
            key = clean_text(cells[0].xpath("string(.)").get())
            value = clean_text(" ".join(cell.xpath("string(.)").get() or "" for cell in cells[1:]))
            if key and value and len(key) <= 100 and key.casefold() != value.casefold():
                pairs.append((key, value))
        for term in response.css("dl dt"):
            key = clean_text(term.xpath("string(.)").get())
            value = clean_text(term.xpath("string(following-sibling::dd[1])").get())
            if key and value and len(key) <= 100:
                pairs.append((key, value))
        return pairs[:300]

    def parse_product(
        self,
        response: HtmlResponse,
        *,
        inherited_category_path: list[str] | None = None,
        construction_context: bool = False,
    ) -> dict[str, Any]:
        documents, product_json_ld = self.json_ld(response)
        fields, additional = self._json_ld_fields(product_json_ld)
        dom_fields: dict[str, Any] = {}

        configured_fields = self.config.selectors.fields
        for name in set(_DEFAULT_FIELDS) | set(configured_fields):
            rules = (
                (configured_fields[name],)
                if name in configured_fields
                else _DEFAULT_FIELDS.get(name, ())
            )
            if value := self._field(response, rules):
                dom_fields[name] = value
                fields[name] = value

        for name, value in list(dom_fields.items()):
            if name not in _RAW_FIELDS:
                additional[name] = value
                dom_fields.pop(name)

        specifications: dict[str, str] = {}
        technical: dict[str, str] = {}
        explicit_pairs = False
        for rule in self.config.selectors.specification_tables:
            pairs = self._specification_pairs(response, rule)
            explicit_pairs = explicit_pairs or bool(pairs)
            target = technical if rule.target == "technical_specifications" else specifications
            for key, value in pairs:
                target.setdefault(key, value)
        if not explicit_pairs:
            for key, value in self._automatic_specifications(response):
                target = technical if _TECHNICAL_KEYS.search(key) else specifications
                target.setdefault(key, value)
        for key, value in additional.items():
            target = technical if _TECHNICAL_KEYS.search(key) else specifications
            target.setdefault(key, clean_text(value) or str(value))

        breadcrumbs = self.breadcrumbs(response)
        structured_path = fields.pop("source_category_path", None)
        source_path = breadcrumbs or structured_path or inherited_category_path or []
        source_path = [value for item in source_path if (value := clean_text(item))]

        image_values = fields.get("images", [])
        if isinstance(image_values, str):
            image_values = [image_values]
        images = list(
            dict.fromkeys(
                urljoin(response.url, image)
                for image in image_values
                if isinstance(image, str) and image.strip()
            )
        )
        fields["images"] = images

        canonical = response.css('link[rel="canonical"]::attr(href)').get()
        canonical_url = urljoin(response.url, canonical) if canonical else response.url
        if urlsplit(canonical_url).hostname != urlsplit(response.url).hostname:
            canonical_url = response.url

        raw_data = {
            "json_ld": documents,
            "selected_json_ld_product": product_json_ld,
            "dom_fields": dom_fields,
            "response_headers": {
                key.decode("latin-1"): [value.decode("latin-1") for value in response.headers.getlist(key)]
                for key in response.headers.keys()
            },
        }
        return {
            "source": self.config.source_id,
            "product_url": canonical_url,
            "fetched_at": datetime.now(UTC),
            "response_status": response.status,
            "body_sha256": hashlib.sha256(response.body).hexdigest(),
            "source_category_path": source_path,
            "construction_context": construction_context,
            "specifications": specifications,
            "technical_specifications": technical,
            "additional_attributes": additional,
            "raw_data": raw_data,
            **fields,
        }


_ACCESS_MARKERS = (
    "verify you are human",
    "checking your browser before accessing",
    "id=\"challenge-form\"",
    "id='challenge-form'",
    "cf-chl-",
    "authentication required",
    "sign in to continue",
)


def access_restriction_reason(response: HtmlResponse) -> str | None:
    """Recognize a challenge/auth wall and stop; never attempt to solve or bypass it."""

    if response.status in {401, 403, 407}:
        return f"access restricted with HTTP {response.status}"
    sample = response.text[:500_000].casefold()
    if marker := next((value for value in _ACCESS_MARKERS if value in sample), None):
        return f"access-control or challenge page detected ({marker})"
    title = clean_text(response.css("title::text").get())
    if title and title.casefold() in {"just a moment...", "attention required!"}:
        return f"access-control or challenge page detected ({title})"
    return None
