"""The two shapes a collected product takes, and the identity that de-duplicates it.

A crawl produces two records for every page it reads. :class:`RawProduct` is what the page said,
kept verbatim; :class:`NormalisedProduct` is what AVAS stores and searches. Both are persisted,
because a normaliser is only ever as good as today's rules — when a mapping turns out wrong, raw
rows can be replayed, whereas a crawl that only kept its own conclusions has to be run again
against the site.

:func:`fingerprint` is what makes a re-crawl idempotent rather than duplicative. A product is
reachable from a category page, a subcategory page and page 4 of a listing, and the collector is
meant to run on a schedule, so "seen this already" is the ordinary case and not an edge one.
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

from pydantic import BaseModel, Field

from ..models import parse_price

#: Query parameters that identify a *visit*, not a product. Left in, the same product fingerprints
#: differently on every crawl and the catalogue fills with duplicates of itself.
_TRACKING_PARAMS = frozenset({
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "utm_id",
    "gclid", "fbclid", "msclkid", "igshid", "ref", "referrer", "source", "src",
    "sessionid", "session_id", "sid", "psid", "clickid", "affid", "aff_id", "cid",
})

_RATING = re.compile(r"([0-5](?:\.\d)?)\s*(?:/|out of)\s*5", re.IGNORECASE)
_BARE_RATING = re.compile(r"^\s*([0-5](?:\.\d{1,2})?)\s*$")
_REVIEWS = re.compile(r"([\d,]+)\s*(?:ratings?|reviews?|votes?)", re.IGNORECASE)
_MOQ = re.compile(
    r"(?:minimum order (?:quantity|qty)|min\.? order|moq)\s*[:\-]?\s*([\d,]+(?:\.\d+)?)\s*([a-z /]*)",
    re.IGNORECASE)
# The unit may lead with a number ("/ 1000 Pieces"), but must not be punctuation alone:
# "₹500/-" quotes no unit at all.
_QUANTITY = re.compile(r"^([\d,]+(?:\.\d+)?)\s*([A-Za-z][A-Za-z .\-]{0,24})?$")
_UNIT_AFTER_PRICE = re.compile(r"(?:/|per)\s*([A-Za-z0-9][A-Za-z0-9 .\-]{0,24})", re.IGNORECASE)


def canonical_url(url: str, base: str | None = None) -> str:
    """A product URL reduced to the part that identifies the product.

    Tracking parameters and fragments are dropped, the remaining query is sorted, and a trailing
    slash is normalised away. Everything else is left alone: plenty of sites carry the product id
    in a query parameter, so stripping the query wholesale would collapse a catalogue into one row.
    """
    absolute = urljoin(base, url) if base else url
    parsed = urlparse(absolute.strip())
    query = sorted(
        (key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=False)
        if key.lower() not in _TRACKING_PARAMS
    )
    path = parsed.path.rstrip("/") or "/"
    return urlunparse((
        parsed.scheme.lower(),
        parsed.netloc.lower(),
        path,
        "",
        urlencode(query),
        "",
    ))


def fingerprint(source_site: str, product_url: str, sku: str | None = None) -> str:
    """Stable identity for one product across runs.

    Keyed on the canonical URL, because that is the one field every site publishes. A SKU is used
    instead only when the caller supplies one *and* the URL carries no path of its own to key on —
    some sites route every product through a single handler and differ only in query parameters
    that are themselves session-scoped.
    """
    site = (source_site or "").strip().lower()
    canonical = canonical_url(product_url)
    parsed = urlparse(canonical)
    if sku and parsed.path in {"", "/"}:
        key = f"{site}|sku|{sku.strip().lower()}"
    else:
        key = f"{site}|url|{canonical}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


class RawProduct(BaseModel):
    """Exactly what the page gave us, before any interpretation.

    Stored alongside the normalised row so a mapping error is recoverable without re-crawling. The
    payload is deliberately untyped: it is evidence, and constraining it would mean discarding the
    parts today's normaliser has no field for — which are precisely the parts a future one needs.
    """

    source_site: str
    product_url: str
    fetched_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    payload: dict[str, Any] = Field(default_factory=dict)

    def fingerprint(self) -> str:
        return fingerprint(self.source_site, self.product_url,
                           _as_text(self.payload.get("sku")))


class NormalisedProduct(BaseModel):
    """One product in the vocabulary AVAS stores and searches.

    Every field but the four identifying ones is optional, and that is not laxity: most listings
    publish a fraction of what the specification asks for, and a collector that invented a brand or
    a unit to make a row acceptable would be filing worse data than one that records the absence.
    """

    # --- identity -------------------------------------------------------------------------
    fingerprint: str = Field(max_length=64)
    source_site: str = Field(max_length=60)
    product_url: str = Field(max_length=1000)
    name: str = Field(max_length=300)

    # --- classification -------------------------------------------------------------------
    category: str = Field(max_length=40, default="GENERAL_CONSTRUCTION")
    subcategory: str | None = Field(default=None, max_length=160)
    source_category_path: str | None = Field(default=None, max_length=500)

    # --- provenance and codes -------------------------------------------------------------
    source_product_id: str | None = Field(default=None, max_length=120)
    brand: str | None = Field(default=None, max_length=160)
    manufacturer: str | None = Field(default=None, max_length=200)
    model_code: str | None = Field(default=None, max_length=120)
    sku: str | None = Field(default=None, max_length=120)
    description: str | None = None

    # --- physical -------------------------------------------------------------------------
    size: str | None = Field(default=None, max_length=200)
    material_composition: str | None = Field(default=None, max_length=200)
    specifications: dict[str, str] = Field(default_factory=dict)
    attributes: dict[str, str] = Field(default_factory=dict)

    # --- commercial -----------------------------------------------------------------------
    price: Decimal | None = None
    discount_price: Decimal | None = None
    currency: str = "INR"
    unit: str | None = Field(default=None, max_length=40)
    minimum_order_quantity: Decimal | None = None
    minimum_order_unit: str | None = Field(default=None, max_length=40)
    availability: str | None = Field(default=None, max_length=60)

    # --- seller ---------------------------------------------------------------------------
    seller_name: str | None = Field(default=None, max_length=200)
    seller_location: str | None = Field(default=None, max_length=200)
    seller_city: str | None = Field(default=None, max_length=120)
    seller_state: str | None = Field(default=None, max_length=120)

    # --- reputation and media -------------------------------------------------------------
    rating: Decimal | None = None
    review_count: int | None = None
    image_urls: list[str] = Field(default_factory=list)

    #: The verbatim reading this row was derived from.
    raw: dict[str, Any] = Field(default_factory=dict)

    def fact_count(self) -> int:
        """How much this row actually says, beyond its name.

        Used to choose between two readings of the same product: a listing card and the detail page
        behind it describe one thing, and the fuller reading should be the one kept.
        """
        return sum(1 for value in (
            self.price, self.brand, self.description, self.sku, self.unit, self.seller_name,
            self.size, self.material_composition, self.manufacturer, self.model_code,
            self.specifications or None, self.image_urls or None, self.rating,
        ) if value)

    def to_ingest(self) -> dict[str, Any]:
        """Renders the platform's ``POST /api/v1/admin/catalog/products`` product shape."""
        return _without_nulls({
            "fingerprint": self.fingerprint,
            "sourceSite": self.source_site,
            "productUrl": self.product_url,
            "name": self.name,
            "category": self.category,
            "subcategory": self.subcategory,
            "sourceCategoryPath": self.source_category_path,
            "sourceProductId": self.source_product_id,
            "brand": self.brand,
            "manufacturer": self.manufacturer,
            "modelCode": self.model_code,
            "sku": self.sku,
            "description": self.description,
            "size": self.size,
            "materialComposition": self.material_composition,
            "specifications": self.specifications or None,
            "attributes": self.attributes or None,
            "price": _as_number(self.price),
            "discountPrice": _as_number(self.discount_price),
            "currency": self.currency,
            "unit": self.unit,
            "minimumOrderQuantity": _as_number(self.minimum_order_quantity),
            "minimumOrderUnit": self.minimum_order_unit,
            "availability": self.availability,
            "sellerName": self.seller_name,
            "sellerLocation": self.seller_location,
            "sellerCity": self.seller_city,
            "sellerState": self.seller_state,
            "rating": _as_number(self.rating),
            "reviewCount": self.review_count,
            "imageUrls": self.image_urls or None,
            "raw": self.raw or None,
        })


def _without_nulls(payload: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in payload.items() if value is not None}


def _as_number(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _as_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


# --- field parsers -------------------------------------------------------------------------
#
# Each returns None rather than raising. A listing that omits a rating is the normal case, not an
# error condition, and a parser that threw would turn "this page had no reviews" into "this page
# could not be collected".


def parse_rating(text: str | None) -> Decimal | None:
    """A 0-5 rating from ``4.3 out of 5``, ``4.3/5`` or a bare ``4.3``."""
    if text is None:
        return None
    candidate = str(text).strip()
    match = _RATING.search(candidate) or _BARE_RATING.match(candidate)
    if not match:
        return None
    try:
        value = Decimal(match.group(1))
    except InvalidOperation:
        return None
    return value if Decimal(0) <= value <= Decimal(5) else None


def parse_review_count(text: str | None) -> int | None:
    """A review count from ``1,204 ratings`` or a bare integer."""
    if text is None:
        return None
    candidate = str(text).strip()
    match = _REVIEWS.search(candidate)
    digits = match.group(1) if match else (candidate if candidate.replace(",", "").isdigit() else None)
    if digits is None:
        return None
    try:
        value = int(digits.replace(",", ""))
    except ValueError:
        return None
    return value if value >= 0 else None


def parse_quantity(text: str | None) -> tuple[Decimal | None, str | None]:
    """Quantity and unit from a bare ``20 Bags``.

    For values that arrive already labelled — a specification row whose label said "Minimum Order
    Quantity" — where the prefix :func:`parse_minimum_order` looks for has been stripped away by
    the table itself.
    """
    if not text:
        return None, None
    match = _QUANTITY.match(str(text).strip())
    if not match:
        return None, None
    try:
        quantity = Decimal(match.group(1).replace(",", ""))
    except InvalidOperation:
        return None, None
    unit = " ".join(match.group(2).split()).strip(" /.") or None
    return (quantity if quantity > 0 else None), (unit[:40] if unit else None)


def parse_minimum_order(text: str | None) -> tuple[Decimal | None, str | None]:
    """Quantity and unit from free text such as ``Minimum Order Quantity: 1000 Piece``.

    The prefix is required here. Reading any number in a description as a minimum order would turn
    "9x4x3 inch, 1000 per pallet" into an order constraint the seller never stated.
    """
    if not text:
        return None, None
    match = _MOQ.search(text)
    if not match:
        return None, None
    try:
        quantity = Decimal(match.group(1).replace(",", ""))
    except InvalidOperation:
        return None, None
    unit = " ".join(match.group(2).split()).strip(" /") or None
    return (quantity if quantity > 0 else None), (unit[:40] if unit else None)


def parse_price_unit(text: str | None) -> str | None:
    """The unit a price is quoted in, from ``₹ 7,200 / 1000 Pieces``.

    The site's own wording is kept rather than mapped onto the takeoff vocabulary. This catalogue
    describes what sellers offer; the price collector's unit normalisation exists to make a rate
    *comparable to a takeoff line*, which is a question this data is not being asked.
    """
    if not text:
        return None
    match = _UNIT_AFTER_PRICE.search(text)
    if not match:
        return None
    unit = " ".join(match.group(1).split()).strip(" .-")
    return unit[:40] or None


def parse_money(text: str | None) -> Decimal | None:
    """A rupee amount, reusing the price collector's parser so the two agree."""
    return parse_price(text)


def absolute_images(urls: list[str] | None, base: str) -> list[str]:
    """Image URLs made absolute and de-duplicated, keeping the page's own order.

    Order matters: the first image is the one a listing leads with, and a UI showing a random
    thumbnail from the set looks broken in a way a wrong field does not.
    """
    if not urls:
        return []
    seen: set[str] = set()
    resolved: list[str] = []
    for url in urls:
        if not url:
            continue
        candidate = urljoin(base, str(url).strip())
        if not candidate.lower().startswith(("http://", "https://")):
            continue
        if len(candidate) > 1000 or candidate in seen:
            continue
        seen.add(candidate)
        resolved.append(candidate)
    return resolved
