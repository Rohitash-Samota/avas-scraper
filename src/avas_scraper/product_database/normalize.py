"""Pure normalization pipeline from a raw scrape to product and listing records."""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urljoin

from .identity import canonicalize_url, listing_identity, product_identity
from .models import Listing, Product, ProductRecord, RawProduct, StockStatus
from .taxonomy import classify_construction_product

_MISSING_TEXT = {
    "",
    "-",
    "--",
    "n/a",
    "na",
    "nil",
    "none",
    "not available",
    "null",
    "unknown",
}
_UNPRICED = (
    "ask for price",
    "call for price",
    "contact for price",
    "contact supplier",
    "get quote",
    "price on request",
    "request a quote",
)
_NUMBER = re.compile(r"[-+]?\d(?:[\d\s,.']*\d)?")


def normalize_whitespace(value: Any) -> str | None:
    """Unicode-normalize, collapse all whitespace and turn blank values into ``None``."""

    if value is None:
        return None
    text = unicodedata.normalize("NFKC", str(value)).replace("\u00a0", " ")
    text = re.sub(r"\s+", " ", text).strip()
    return text or None


def _decimal_token(token: str) -> Decimal | None:
    token = token.replace(" ", "").replace("'", "")
    if not token:
        return None
    if "," in token and "." in token:
        # The final separator is decimal; earlier separators are thousands (US or European form).
        decimal_separator = "," if token.rfind(",") > token.rfind(".") else "."
        grouping_separator = "." if decimal_separator == "," else ","
        token = token.replace(grouping_separator, "")
        token = token.replace(decimal_separator, ".")
    elif "," in token:
        pieces = token.split(",")
        if len(pieces) == 2 and len(pieces[-1]) in {1, 2}:
            token = ".".join(pieces)
        else:
            token = "".join(pieces)
    elif token.count(".") > 1:
        pieces = token.split(".")
        if len(pieces[-1]) in {1, 2}:
            token = "".join(pieces[:-1]) + "." + pieces[-1]
        else:
            token = "".join(pieces)
    try:
        value = Decimal(token)
    except InvalidOperation:
        return None
    return value if value.is_finite() and value >= 0 else None


def normalize_decimal(value: Any) -> Decimal | None:
    """Read a non-negative finite decimal from common marketplace number formats."""

    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() and value >= 0 else None
    if isinstance(value, int):
        return Decimal(value) if value >= 0 else None
    if isinstance(value, float):
        return Decimal(str(value)) if math.isfinite(value) and value >= 0 else None
    text = normalize_whitespace(value)
    if not text or text.casefold() in _MISSING_TEXT:
        return None
    match = _NUMBER.search(text)
    return _decimal_token(match.group()) if match else None


def normalize_price(value: Any) -> Decimal | None:
    """Normalize the first advertised amount, retaining the complete source text on RawProduct."""

    text = normalize_whitespace(value)
    if text and any(marker in text.casefold() for marker in _UNPRICED):
        return None
    amount = normalize_decimal(value)
    if amount is None or not text:
        return amount
    lowered = text.casefold()
    multiplier = Decimal("1")
    if re.search(r"\b(?:crore|cr)\b", lowered):
        multiplier = Decimal("10000000")
    elif re.search(r"\b(?:lakh|lac)\b", lowered):
        multiplier = Decimal("100000")
    elif re.search(r"\b(?:million|mn)\b", lowered):
        multiplier = Decimal("1000000")
    elif re.search(r"(?<=\d)\s*k\b|\bthousand\b", lowered):
        multiplier = Decimal("1000")
    return amount * multiplier


_CURRENCY_NAMES = {
    "₹": "INR",
    "inr": "INR",
    "rs": "INR",
    "rupee": "INR",
    "rupees": "INR",
    "$": "USD",
    "usd": "USD",
    "us$": "USD",
    "€": "EUR",
    "eur": "EUR",
    "£": "GBP",
    "gbp": "GBP",
    "aed": "AED",
    "sar": "SAR",
    "cad": "CAD",
    "aud": "AUD",
    "sgd": "SGD",
    "jpy": "JPY",
    "cny": "CNY",
}


def normalize_currency(value: Any = None, price_text: Any = None) -> str | None:
    """Return a three-letter ISO currency code from an explicit field or price text."""

    candidates = [normalize_whitespace(value), normalize_whitespace(price_text)]
    for text in candidates:
        if not text:
            continue
        lowered = text.casefold()
        # Codes/names take priority over ambiguous symbols such as '$'.
        for marker, code in _CURRENCY_NAMES.items():
            if marker.isalpha() and re.search(rf"(?<!\w){re.escape(marker)}(?!\w)", lowered):
                return code
        if re.search(r"(?<!\w)rs\.?(?!\w)", lowered) or "₹" in text:
            return "INR"
        for symbol in ("€", "£", "$"):
            if symbol in text:
                return _CURRENCY_NAMES[symbol]
        explicit = re.sub(r"[^A-Za-z]", "", text).upper()
        if len(explicit) == 3:
            return explicit
    return None


_UNITS = {
    "pc": "piece",
    "pcs": "piece",
    "piece": "piece",
    "pieces": "piece",
    "no": "piece",
    "nos": "piece",
    "number": "piece",
    "numbers": "piece",
    "unit": "piece",
    "units": "piece",
    "each": "piece",
    "bag": "bag",
    "bags": "bag",
    "sack": "bag",
    "sacks": "bag",
    "kg": "kg",
    "kgs": "kg",
    "kilogram": "kg",
    "kilograms": "kg",
    "g": "g",
    "gm": "g",
    "gram": "g",
    "grams": "g",
    "ton": "tonne",
    "tons": "tonne",
    "tonne": "tonne",
    "tonnes": "tonne",
    "metric ton": "tonne",
    "mt": "tonne",
    "lb": "lb",
    "lbs": "lb",
    "mm": "mm",
    "millimeter": "mm",
    "millimeters": "mm",
    "cm": "cm",
    "centimeter": "cm",
    "centimeters": "cm",
    "m": "m",
    "meter": "m",
    "meters": "m",
    "metre": "m",
    "metres": "m",
    "in": "in",
    "inch": "in",
    "inches": "in",
    "ft": "ft",
    "foot": "ft",
    "feet": "ft",
    "sqm": "m2",
    "sq m": "m2",
    "square meter": "m2",
    "square meters": "m2",
    "square metre": "m2",
    "square metres": "m2",
    "m2": "m2",
    "sqft": "ft2",
    "sq ft": "ft2",
    "square foot": "ft2",
    "square feet": "ft2",
    "ft2": "ft2",
    "cum": "m3",
    "cu m": "m3",
    "cubic meter": "m3",
    "cubic meters": "m3",
    "cubic metre": "m3",
    "cubic metres": "m3",
    "m3": "m3",
    "cu ft": "ft3",
    "cubic foot": "ft3",
    "cubic feet": "ft3",
    "ft3": "ft3",
    "l": "L",
    "ltr": "L",
    "litre": "L",
    "litres": "L",
    "liter": "L",
    "liters": "L",
    "ml": "mL",
    "box": "box",
    "boxes": "box",
    "bundle": "bundle",
    "bundles": "bundle",
    "roll": "roll",
    "rolls": "roll",
    "sheet": "sheet",
    "sheets": "sheet",
    "set": "set",
    "sets": "set",
    "pair": "pair",
    "pairs": "pair",
    "pallet": "pallet",
    "pallets": "pallet",
}


def normalize_unit(value: Any) -> str | None:
    """Normalize common singular/plural construction units to stable machine values."""

    text = normalize_whitespace(value)
    if not text:
        return None
    key = text.casefold().strip(" .,:;()")
    key = re.sub(r"^(?:per|each)\s+", "", key).lstrip("/@ ")
    key = key.replace("square ", "square ").replace("sq.", "sq").replace("cu.", "cu")
    key = key.replace("m²", "m2").replace("ft²", "ft2").replace("m³", "m3").replace("ft³", "ft3")
    key = re.sub(r"\s+", " ", key).strip()
    return _UNITS.get(key, key if key not in _MISSING_TEXT else None)


normalize_unit_of_measurement = normalize_unit


def normalize_moq(value: Any, unit: Any = None) -> tuple[Decimal | None, str | None]:
    """Split minimum-order text into a Decimal quantity and normalized unit."""

    quantity = normalize_decimal(value)
    explicit_unit = normalize_unit(unit)
    if quantity is None or not isinstance(value, str):
        return quantity, explicit_unit
    match = _NUMBER.search(value)
    suffix = value[match.end() :] if match else ""
    suffix = re.sub(r"^[\s:;,@/\-]+", "", suffix)
    suffix = re.sub(r"\b(?:minimum|order|quantity|qty|moq|at least|min)\b", " ", suffix, flags=re.I)
    parsed_unit = normalize_unit(suffix)
    return quantity, parsed_unit or explicit_unit


normalize_minimum_order_quantity = normalize_moq


def normalize_stock_status(availability: Any = None, stock_status: Any = None) -> StockStatus:
    """Map site wording to a common status, checking negative phrases before positive ones."""

    values = [item for item in (stock_status, availability) if item is not None]
    for item in values:
        if isinstance(item, bool):
            return StockStatus.IN_STOCK if item else StockStatus.OUT_OF_STOCK
        if isinstance(item, (int, float, Decimal)) and not isinstance(item, bool):
            return StockStatus.IN_STOCK if item > 0 else StockStatus.OUT_OF_STOCK
    text = " ".join(filter(None, (normalize_whitespace(item) for item in values))).casefold()
    if not text:
        return StockStatus.UNKNOWN
    if any(marker in text for marker in ("discontinued", "no longer available", "end of life")):
        return StockStatus.DISCONTINUED
    if any(
        marker in text
        for marker in (
            "out of stock",
            "outofstock",
            "not in stock",
            "sold out",
            "unavailable",
            "not available",
            "no stock",
        )
    ):
        return StockStatus.OUT_OF_STOCK
    if any(marker in text for marker in ("pre-order", "preorder", "pre order", "coming soon")):
        return StockStatus.PREORDER
    if any(marker in text for marker in ("back-order", "backorder", "back order")):
        return StockStatus.BACKORDER
    if re.search(r"\bonly\s+\d+\s+left\b", text) or any(
        marker in text for marker in ("low stock", "limited stock", "few left")
    ):
        return StockStatus.LIMITED
    if any(marker in text for marker in ("in stock", "instock", "available", "ready to ship")):
        return StockStatus.IN_STOCK
    return StockStatus.UNKNOWN


def normalize_rating(value: Any, *, target_scale: Decimal = Decimal("5")) -> Decimal | None:
    """Normalize ratings expressed as x/y or percentages onto a five-point scale."""

    text = normalize_whitespace(value)
    if not text:
        return None
    ratio = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:/|out\s+of)\s*(\d+(?:[.,]\d+)?)", text, re.I)
    if ratio:
        numerator = _decimal_token(ratio.group(1))
        denominator = _decimal_token(ratio.group(2))
        if numerator is None or not denominator or numerator > denominator:
            return None
        return numerator * target_scale / denominator
    amount = normalize_decimal(value)
    if amount is None:
        return None
    if "%" in text:
        return amount * target_scale / Decimal("100") if amount <= 100 else None
    return amount if amount <= target_scale else None


def normalize_review_count(value: Any) -> int | None:
    text = normalize_whitespace(value)
    amount = normalize_decimal(value)
    if amount is None:
        return None
    if text:
        lowered = text.casefold()
        if re.search(r"(?<=\d)\s*k\b|\bthousand\b", lowered):
            amount *= Decimal("1000")
        elif re.search(r"(?<=\d)\s*m\b|\bmillion\b", lowered):
            amount *= Decimal("1000000")
    return int(amount)


def _normalize_structure(value: Any) -> Any:
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for raw_key in sorted(value, key=lambda item: str(item).casefold()):
            key = normalize_whitespace(raw_key)
            if not key:
                continue
            normalized = _normalize_structure(value[raw_key])
            if key in result and result[key] != normalized:
                existing = result[key]
                result[key] = (
                    [*existing, normalized] if isinstance(existing, list) else [existing, normalized]
                )
            else:
                result[key] = normalized
        return result
    if isinstance(value, list):
        return [_normalize_structure(item) for item in value]
    if isinstance(value, tuple):
        return [_normalize_structure(item) for item in value]
    if isinstance(value, str):
        return normalize_whitespace(value)
    return value


def _combined_size(raw: RawProduct) -> str | None:
    values = [normalize_whitespace(item) for item in (raw.size_dimensions, raw.size, raw.dimensions)]
    unique = list(dict.fromkeys(item for item in values if item))
    return "; ".join(unique) or None


def _images(raw: RawProduct) -> list[str]:
    output: list[str] = []
    for image in raw.product_images or []:
        if not (cleaned := normalize_whitespace(image)):
            continue
        absolute = urljoin(raw.product_page_url or "", cleaned)
        normalized = canonicalize_url(absolute)
        if normalized and normalized not in output:
            output.append(normalized)
    return output


def _price_unit(value: Any) -> str | None:
    text = normalize_whitespace(value)
    if not text:
        return None
    match = re.search(r"(?:/|\bper\b)\s*([A-Za-z²³. ]{1,30})", text, re.I)
    return normalize_unit(match.group(1)) if match else None


def normalize_raw_product(
    raw: RawProduct | Mapping[str, Any],
    *,
    default_currency: str | None = None,
) -> ProductRecord:
    """Validate and normalize one observation without failing on absent product fields."""

    if not isinstance(raw, RawProduct):
        raw = RawProduct.model_validate(raw)
    classification = classify_construction_product(raw)

    name = normalize_whitespace(raw.product_name)
    description = normalize_whitespace(raw.product_description)
    brand = normalize_whitespace(raw.brand)
    manufacturer = normalize_whitespace(raw.manufacturer)
    material = normalize_whitespace(raw.material)
    model = normalize_whitespace(raw.model)
    sku = normalize_whitespace(raw.sku)
    product_code = normalize_whitespace(raw.product_code)
    size_dimensions = _combined_size(raw)
    specifications = _normalize_structure(raw.specifications)
    technical_specifications = _normalize_structure(raw.technical_specifications)
    manufacturer_details = _normalize_structure(raw.manufacturer_details)
    additional_attributes = _normalize_structure(raw.additional_attributes or {})
    images = _images(raw)

    product_id = product_identity(
        brand=brand,
        manufacturer=manufacturer,
        sku=sku,
        product_code=product_code,
        model=model,
        name=name,
        description=description,
        category=classification.category,
        subcategory=classification.subcategory,
        material=material,
        size_dimensions=size_dimensions,
        specifications=specifications,
        technical_specifications=technical_specifications,
        manufacturer_details=manufacturer_details,
        source=raw.source,
        product_url=raw.product_page_url,
    )
    product = Product(
        product_id=product_id,
        name=name,
        category=classification.category,
        subcategory=classification.subcategory,
        brand=brand,
        manufacturer=manufacturer,
        description=description,
        material=material,
        size_dimensions=size_dimensions,
        model=model,
        sku=sku,
        product_code=product_code,
        specifications=specifications,
        technical_specifications=technical_specifications,
        manufacturer_details=manufacturer_details,
        images=images,
        additional_attributes=additional_attributes,
    )

    product_url = canonicalize_url(raw.product_page_url)
    seller_name = normalize_whitespace(raw.seller_name)
    supplier_name = normalize_whitespace(raw.supplier_name)
    price = normalize_price(raw.price)
    discount_price = normalize_price(raw.discount_price)
    currency = normalize_currency(raw.currency or default_currency, raw.price or raw.discount_price)
    unit = normalize_unit(raw.unit_of_measurement) or _price_unit(raw.price)
    moq, moq_unit = normalize_moq(raw.minimum_order_quantity, raw.minimum_order_unit or unit)
    availability_parts = [
        item
        for item in (
            normalize_whitespace(raw.stock_status),
            normalize_whitespace(raw.availability),
        )
        if item
    ]
    availability_text = " | ".join(dict.fromkeys(availability_parts)) or None
    listing = Listing(
        listing_id=listing_identity(raw.source, product_url, seller_name or supplier_name),
        product_id=product_id,
        source=normalize_whitespace(raw.source) or raw.source,
        product_url=product_url,
        seller_name=seller_name,
        supplier_name=supplier_name,
        supplier_location=normalize_whitespace(raw.supplier_location),
        price=price,
        discount_price=discount_price,
        currency=currency,
        unit_of_measurement=unit,
        minimum_order_quantity=moq,
        minimum_order_unit=moq_unit,
        stock_status=normalize_stock_status(raw.availability, raw.stock_status),
        availability_text=availability_text,
        product_rating=normalize_rating(raw.product_rating),
        number_of_reviews=normalize_review_count(raw.number_of_reviews),
        fetched_at=raw.fetched_at,
    )

    warnings: list[str] = []
    if not name:
        warnings.append("missing_product_name")
    if not product_url:
        warnings.append("missing_product_url")
    if raw.price is not None and price is None:
        warnings.append("unrecognized_price")
    if raw.discount_price is not None and discount_price is None:
        warnings.append("unrecognized_discount_price")
    if raw.minimum_order_quantity is not None and moq is None:
        warnings.append("unrecognized_minimum_order_quantity")
    if raw.product_rating is not None and listing.product_rating is None:
        warnings.append("unrecognized_product_rating")
    if not classification.construction_related:
        warnings.append("not_classified_as_construction")
    return ProductRecord(
        raw=raw,
        product=product,
        listing=listing,
        classification=classification,
        warnings=warnings,
    )


normalize_product = normalize_raw_product


__all__ = [
    "normalize_currency",
    "normalize_decimal",
    "normalize_minimum_order_quantity",
    "normalize_moq",
    "normalize_price",
    "normalize_product",
    "normalize_rating",
    "normalize_raw_product",
    "normalize_review_count",
    "normalize_stock_status",
    "normalize_unit",
    "normalize_unit_of_measurement",
    "normalize_whitespace",
]
