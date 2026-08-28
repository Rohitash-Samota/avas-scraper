"""Reads a product from the structured data a page already publishes about itself.

Most e-commerce pages describe their own products in schema.org markup, because that is what puts
them in Google's product results. Reading that instead of the visual markup is what makes a new
site cheap to add: the same extractor works across sites that share nothing visually, and it keeps
working through a redesign that would break every CSS selector written against the page.

Three formats are tried in order of how much they carry:

1. **JSON-LD** — a complete ``Product`` object, and by far the richest.
2. **Microdata** — the same vocabulary expressed as ``itemprop`` attributes.
3. **OpenGraph** — a title, an image and sometimes a price. Thin, but present nearly everywhere.

Nothing here raises on missing or malformed data. A page that publishes half a Product object is
the normal case, and the fields that are present are still worth having.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from selectolax.parser import HTMLParser, Node

log = logging.getLogger(__name__)

#: schema.org types that describe a thing for sale. ``@type`` is often an array, and subtypes such
#: as ``IndividualProduct`` are used by larger catalogues.
_PRODUCT_TYPES = {"product", "individualproduct", "productmodel", "productgroup", "offer", "vehicle"}


def json_ld_nodes(tree: HTMLParser) -> list[dict[str, Any]]:
    """Every JSON-LD object on the page, flattened out of ``@graph`` and top-level arrays.

    Malformed blocks are skipped rather than failing the page: sites routinely emit one broken
    script alongside three good ones, most often by templating an unescaped quote into a
    description.
    """
    nodes: list[dict[str, Any]] = []
    for script in tree.css('script[type="application/ld+json"]'):
        text = script.text(strip=False)
        if not text or not text.strip():
            continue
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as error:
            log.debug("skipping malformed JSON-LD block: %s", error)
            continue
        nodes.extend(_flatten(parsed))
    return nodes


def _flatten(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, list):
        return [node for item in value for node in _flatten(item)]
    if isinstance(value, dict):
        found = [value]
        graph = value.get("@graph")
        if graph is not None:
            found.extend(_flatten(graph))
        return found
    return []


def _types(node: dict[str, Any]) -> set[str]:
    raw = node.get("@type") or node.get("type")
    if raw is None:
        return set()
    values = raw if isinstance(raw, list) else [raw]
    return {str(value).split("/")[-1].strip().lower() for value in values}


def find_product(tree: HTMLParser) -> dict[str, Any] | None:
    """The page's own Product object, if it publishes one.

    When several are present — a listing page embedding one object per card — the richest is
    chosen, because on a detail page that is the page's subject and on a listing page any of them
    is equally arbitrary.
    """
    candidates = [node for node in json_ld_nodes(tree) if _types(node) & _PRODUCT_TYPES]
    if not candidates:
        return None
    return max(candidates, key=lambda node: len(node))


def breadcrumbs(tree: HTMLParser) -> list[str]:
    """The site's own category path, from JSON-LD first and visible markup second.

    This is the strongest classification signal a page carries: a breadcrumb reading
    "Building Material > Cement" is the site telling us what it thinks the product is, which beats
    anything inferable from the product's name.
    """
    for node in json_ld_nodes(tree):
        if "breadcrumblist" not in _types(node):
            continue
        items = node.get("itemListElement")
        if not isinstance(items, list):
            continue
        trail = []
        for item in items:
            if not isinstance(item, dict):
                continue
            name = item.get("name") or _text_of(item.get("item"))
            if name:
                trail.append(str(name).strip())
        if trail:
            return trail

    for selector in ('nav[aria-label="breadcrumb"] a', ".breadcrumb a", ".breadcrumbs a",
                     '[itemtype*="BreadcrumbList"] [itemprop="name"]'):
        found = [node.text(strip=True) for node in tree.css(selector)]
        trail = [text for text in found if text]
        if trail:
            return trail
    return []


def _text_of(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, dict):
        for key in ("name", "@id", "value", "text", "url"):
            found = value.get(key)
            if isinstance(found, str) and found.strip():
                return found.strip()
    if isinstance(value, list):
        for item in value:
            found = _text_of(item)
            if found:
                return found
    return None


def text(node: dict[str, Any] | None, *keys: str) -> str | None:
    """The first of ``keys`` that resolves to text, following schema.org's nesting conventions."""
    if not node:
        return None
    for key in keys:
        found = _text_of(node.get(key))
        if found:
            return found
    return None


def offers(node: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Every offer on a Product, including the members of an AggregateOffer."""
    if not node:
        return []
    raw = node.get("offers")
    found: list[dict[str, Any]] = []
    for candidate in (raw if isinstance(raw, list) else [raw]):
        if not isinstance(candidate, dict):
            continue
        found.append(candidate)
        nested = candidate.get("offers")
        if isinstance(nested, list):
            found.extend(item for item in nested if isinstance(item, dict))
    return found


def images(node: dict[str, Any] | None, tree: HTMLParser) -> list[str]:
    """Product images, preferring the ones the page declared as such.

    ``<img>`` tags on the page are deliberately *not* swept up as a fallback: on a product page they
    are as likely to be a payment-methods strip or a trust badge as the product, and a catalogue
    whose images are sometimes a Visa logo is worse than one with no image.
    """
    collected: list[str] = []
    if node:
        raw = node.get("image")
        for candidate in (raw if isinstance(raw, list) else [raw]):
            found = _text_of(candidate)
            if found:
                collected.append(found)
    for meta in tree.css('meta[property="og:image"], meta[property="og:image:secure_url"]'):
        content = meta.attributes.get("content")
        if content:
            collected.append(content)
    return collected


def additional_properties(node: dict[str, Any] | None) -> dict[str, str]:
    """``additionalProperty`` PropertyValue pairs, which is where specification tables usually live."""
    if not node:
        return {}
    raw = node.get("additionalProperty")
    pairs: dict[str, str] = {}
    for candidate in (raw if isinstance(raw, list) else [raw]):
        if not isinstance(candidate, dict):
            continue
        name = _text_of(candidate.get("name")) or _text_of(candidate.get("propertyID"))
        value = _text_of(candidate.get("value")) or _text_of(candidate.get("unitText"))
        if name and value:
            pairs[name[:120]] = value[:500]
    return pairs


def microdata_product(tree: HTMLParser) -> dict[str, Any]:
    """The same vocabulary read from ``itemprop`` attributes, for pages without JSON-LD."""
    scope = None
    for node in tree.css("[itemtype]"):
        itemtype = (node.attributes.get("itemtype") or "").lower()
        if itemtype.rstrip("/").split("/")[-1] in _PRODUCT_TYPES:
            scope = node
            break
    if scope is None:
        return {}

    found: dict[str, Any] = {}
    for node in scope.css("[itemprop]"):
        name = node.attributes.get("itemprop")
        value = _microdata_value(node)
        if not name or not value:
            continue
        # First wins: markup repeats itemprop for a summary and a detail block, and the summary
        # near the top of the page is the one describing the product itself.
        found.setdefault(name, value)
    return found


def _microdata_value(node: Node) -> str | None:
    for attribute in ("content", "src", "href", "datetime"):
        value = node.attributes.get(attribute)
        if value and value.strip():
            return value.strip()
    value = node.text(strip=True)
    return " ".join(value.split()) if value else None


def open_graph(tree: HTMLParser) -> dict[str, str]:
    """OpenGraph and Twitter card metadata, keyed without the vendor prefix."""
    found: dict[str, str] = {}
    for meta in tree.css("meta[property], meta[name]"):
        key = meta.attributes.get("property") or meta.attributes.get("name") or ""
        content = meta.attributes.get("content")
        if not content or not content.strip():
            continue
        key = key.strip().lower()
        if key.startswith(("og:", "twitter:", "product:")):
            found.setdefault(key, content.strip())
    return found


def specification_table(tree: HTMLParser, selectors: tuple[str, ...] = ()) -> dict[str, str]:
    """Label/value pairs from a specification table rendered as HTML.

    Sites that publish no ``additionalProperty`` almost always still render a two-column table or a
    definition list, and that table is the single most useful thing on a construction product page:
    grade, size, thickness and finish live there and nowhere else.
    """
    pairs: dict[str, str] = {}
    for selector in (selectors or ("table.specification", "table.specs", "table", "dl")):
        for container in tree.css(selector):
            for row in container.css("tr"):
                cells = row.css("th, td")
                if len(cells) >= 2:
                    _add_pair(pairs, cells[0].text(strip=True), cells[1].text(strip=True))
            labels = container.css("dt")
            values = container.css("dd")
            for label, value in zip(labels, values, strict=False):
                _add_pair(pairs, label.text(strip=True), value.text(strip=True))
        if pairs:
            return pairs
    return pairs


def _add_pair(pairs: dict[str, str], label: str | None, value: str | None) -> None:
    if not label or not value:
        return
    key = " ".join(label.split()).strip(" :")
    text_value = " ".join(value.split())
    if key and text_value and len(pairs) < 60:
        pairs.setdefault(key[:120], text_value[:500])
