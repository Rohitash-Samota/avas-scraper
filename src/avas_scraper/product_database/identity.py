"""Stable product/listing identifiers and conservative URL canonicalization."""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from enum import Enum
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import BaseModel

IDENTITY_VERSION = "construction-product-identity-1"

_TRACKING_PARAMETERS = {
    "_ga",
    "_gl",
    "aff_id",
    "affiliate_id",
    "dclid",
    "fbclid",
    "gclid",
    "igshid",
    "mc_cid",
    "mc_eid",
    "msclkid",
    "ref",
    "referrer",
    "yclid",
}
_TRACKING_PREFIXES = ("utm_",)
_PLACEHOLDERS = {
    "",
    "-",
    "--",
    "n/a",
    "na",
    "nil",
    "none",
    "not applicable",
    "not available",
    "null",
    "unknown",
}


def _is_tracking_parameter(name: str) -> bool:
    lowered = name.casefold()
    return lowered in _TRACKING_PARAMETERS or lowered.startswith(_TRACKING_PREFIXES)


def canonicalize_url(url: str | None) -> str | None:
    """Remove fragments/known tracking parameters while preserving product variants.

    The scheme and hostname are case-normalized, default ports are omitted, and remaining query
    pairs are sorted so their order cannot perturb an identity.  No path component is removed and
    semantic parameters such as ``variant``, ``sku``, ``size`` and ``color`` are retained.
    """

    if url is None or not (value := str(url).strip()):
        return None
    try:
        parts = urlsplit(value)
    except ValueError:
        # Even malformed source data can be fingerprinted; a fragment is never product identity.
        return value.split("#", 1)[0] or None

    netloc = parts.netloc
    if parts.hostname:
        hostname = parts.hostname.casefold()
        if ":" in hostname and not hostname.startswith("["):
            hostname = f"[{hostname}]"
        try:
            port = parts.port
        except ValueError:
            port = None
        if port is not None and not (
            (parts.scheme.casefold() == "http" and port == 80)
            or (parts.scheme.casefold() == "https" and port == 443)
        ):
            hostname = f"{hostname}:{port}"
        userinfo = parts.netloc.rsplit("@", 1)[0] if "@" in parts.netloc else ""
        netloc = f"{userinfo}@{hostname}" if userinfo else hostname

    try:
        pairs = [
            (name, item)
            for name, item in parse_qsl(parts.query, keep_blank_values=True)
            if not _is_tracking_parameter(name)
        ]
    except ValueError:
        pairs = []
    pairs.sort(key=lambda pair: (pair[0].casefold(), pair[0], pair[1]))
    query = urlencode(pairs, doseq=True)
    return urlunsplit((parts.scheme.casefold(), netloc, parts.path, query, ""))


canonical_url = canonicalize_url


def _identity_text(value: Any) -> str | None:
    if value is None:
        return None
    text = unicodedata.normalize("NFKC", str(value))
    text = re.sub(r"\s+", " ", text).strip().casefold()
    return None if text in _PLACEHOLDERS else text


def _canonical_value(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return _canonical_value(value.model_dump(mode="python", exclude_none=True))
    if isinstance(value, Enum):
        return _canonical_value(value.value)
    if isinstance(value, Decimal):
        if not value.is_finite():
            return None
        return format(value.normalize(), "f")
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC).isoformat()
    if isinstance(value, Mapping):
        normalized: dict[str, Any] = {}
        for key, item in sorted(value.items(), key=lambda pair: str(pair[0]).casefold()):
            normalized_key = _identity_text(key)
            if normalized_key is not None:
                normalized[normalized_key] = _canonical_value(item)
        return normalized
    if isinstance(value, (list, tuple)):
        return [_canonical_value(item) for item in value]
    if isinstance(value, (set, frozenset)):
        items = [_canonical_value(item) for item in value]
        return sorted(items, key=lambda item: json.dumps(item, sort_keys=True, default=str))
    if isinstance(value, float):
        return None if not math.isfinite(value) else _identity_text(value)
    if isinstance(value, str):
        return _identity_text(value)
    return value


def _digest(kind: str, payload: Any) -> str:
    encoded = json.dumps(
        {"version": IDENTITY_VERSION, "kind": kind, "payload": _canonical_value(payload)},
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return f"{kind}_{hashlib.sha256(encoded).hexdigest()}"


def _as_values(product: Mapping[str, Any] | BaseModel | None) -> dict[str, Any]:
    if product is None:
        return {}
    if isinstance(product, BaseModel):
        return product.model_dump(mode="python")
    if isinstance(product, Mapping):
        return dict(product)
    raise TypeError("product must be a mapping, Pydantic model, or None")


def product_identity(
    product: Mapping[str, Any] | BaseModel | None = None,
    *,
    brand: Any = None,
    manufacturer: Any = None,
    sku: Any = None,
    product_code: Any = None,
    model: Any = None,
    name: Any = None,
    description: Any = None,
    category: Any = None,
    subcategory: Any = None,
    material: Any = None,
    size_dimensions: Any = None,
    specifications: Any = None,
    technical_specifications: Any = None,
    manufacturer_details: Any = None,
    source: Any = None,
    product_url: Any = None,
) -> str:
    """Build a cross-source product ID using strong codes before a content fingerprint.

    Strong precedence is ``brand`` (or ``manufacturer``) plus ``sku``, ``product_code``, then
    ``model``.  Without a complete strong pair, only intrinsic, non-volatile content is hashed;
    price, stock, seller, ratings, images and observation time never affect product identity.
    ``source`` and ``product_url`` are used only as a last-resort namespace when all intrinsic
    content is absent.
    """

    values = _as_values(product)
    overrides = {
        "brand": brand,
        "manufacturer": manufacturer,
        "sku": sku,
        "product_code": product_code,
        "model": model,
        "name": name,
        "description": description,
        "category": category,
        "subcategory": subcategory,
        "material": material,
        "size_dimensions": size_dimensions,
        "specifications": specifications,
        "technical_specifications": technical_specifications,
        "manufacturer_details": manufacturer_details,
        "source": source,
        "product_url": product_url,
    }
    for key, item in overrides.items():
        if item is not None:
            values[key] = item

    # RawProduct uses explicit field names; normalized Product already uses the short names.
    values.setdefault("name", values.get("product_name"))
    values.setdefault("description", values.get("product_description"))
    values.setdefault("category", values.get("product_category"))
    values.setdefault("product_url", values.get("product_page_url"))

    parties = (("brand", values.get("brand")), ("manufacturer", values.get("manufacturer")))
    codes = (
        ("sku", values.get("sku")),
        ("product_code", values.get("product_code")),
        ("model", values.get("model")),
    )
    party = next(((label, cleaned) for label, value in parties if (cleaned := _identity_text(value))), None)
    code = next(((label, cleaned) for label, value in codes if (cleaned := _identity_text(value))), None)
    if party and code:
        return _digest("prd", {"strategy": "party_code", "party": party, "code": code})

    content = {
        "name": values.get("name"),
        "brand": values.get("brand"),
        "manufacturer": values.get("manufacturer"),
        "sku": values.get("sku"),
        "product_code": values.get("product_code"),
        "model": values.get("model"),
        "description": values.get("description"),
        "category": values.get("category"),
        "subcategory": values.get("subcategory"),
        "material": values.get("material"),
        "size_dimensions": values.get("size_dimensions"),
        "specifications": values.get("specifications"),
        "technical_specifications": values.get("technical_specifications"),
        "manufacturer_details": values.get("manufacturer_details"),
    }
    if any(_canonical_value(item) not in (None, "", [], {}) for item in content.values()):
        return _digest("prd", {"strategy": "content", "content": content})

    return _digest(
        "prd",
        {
            "strategy": "source_url_fallback",
            "source": values.get("source"),
            "product_url": canonicalize_url(values.get("product_url")),
        },
    )


def listing_identity(
    source: str | Mapping[str, Any] | BaseModel,
    product_url: str | None = None,
    seller_name: str | None = None,
    *,
    url: str | None = None,
    canonical_url_value: str | None = None,
    seller: str | None = None,
) -> str:
    """Build an ID from exactly source + canonical product URL + seller identity."""

    if isinstance(source, BaseModel):
        values = source.model_dump(mode="python")
        source_value = values.get("source")
        product_url = product_url or values.get("product_url") or values.get("product_page_url")
        seller_name = seller_name or values.get("seller_name") or values.get("supplier_name")
    elif isinstance(source, Mapping):
        values = source
        source_value = values.get("source")
        product_url = product_url or values.get("product_url") or values.get("product_page_url")
        seller_name = seller_name or values.get("seller_name") or values.get("supplier_name")
    else:
        source_value = source

    product_url = product_url or url or canonical_url_value
    seller_name = seller_name or seller
    if not (normalized_source := _identity_text(source_value)):
        raise ValueError("source is required for listing identity")
    return _digest(
        "lst",
        {
            "source": normalized_source,
            "product_url": canonicalize_url(product_url),
            "seller": _identity_text(seller_name),
        },
    )


generate_product_id = product_identity
make_product_id = product_identity
generate_listing_id = listing_identity
make_listing_id = listing_identity


__all__ = [
    "IDENTITY_VERSION",
    "canonical_url",
    "canonicalize_url",
    "generate_listing_id",
    "generate_product_id",
    "listing_identity",
    "make_listing_id",
    "make_product_id",
    "product_identity",
]
