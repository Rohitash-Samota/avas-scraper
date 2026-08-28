"""The sites this collector knows how to read, and how to add one.

A new construction-material site is a :class:`SiteProfile` entry here. It needs no new code unless
its markup defeats the structured-data reader, and even then the site-specific part is one adapter
class while discovery, pagination, taxonomy, de-duplication and submission stay shared.

**Every profile ships with ``terms_reviewed=False``.** robots.txt governs what a crawler may fetch;
it says nothing about whether a site's terms permit collecting its catalogue, and conflating the
two is how a collector ends up doing something nobody agreed to. Turning a site on is an explicit
act by an operator who has read its terms — either by editing ``terms_reviewed`` here with a note
saying what they checked, or per-run through ``AVAS_SCRAPER_CATALOG_SITES``, which is refused
unless ``AVAS_SCRAPER_CATALOG_TERMS_REVIEWED`` names the same site.
"""

from __future__ import annotations

from ..site import SiteAdapter, SiteProfile
from .generic import GenericStructuredAdapter
from .indiamart import IndiaMartCatalogAdapter

#: IndiaMART's public per-city material directories. The same pages the price collector reads.
INDIAMART = SiteProfile(
    key="indiamart",
    name="IndiaMART directory",
    base_url="https://dir.indiamart.com",
    start_urls=(
        "https://dir.indiamart.com/jaipur/cement.html",
        "https://dir.indiamart.com/jaipur/bricks.html",
        "https://dir.indiamart.com/jaipur/tmt-bars.html",
        "https://dir.indiamart.com/jaipur/vitrified-tiles.html",
        "https://dir.indiamart.com/jaipur/wall-paint.html",
        "https://dir.indiamart.com/jaipur/cpvc-pipes.html",
        "https://dir.indiamart.com/jaipur/sanitary-ware.html",
        "https://dir.indiamart.com/jaipur/electrical-wire.html",
        "https://dir.indiamart.com/jaipur/wooden-door.html",
        "https://dir.indiamart.com/jaipur/plywood.html",
    ),
    terms_reviewed=False,
    terms_note="Confirm IndiaMART's terms permit catalogue collection before enabling.",
    category_link_selectors=("a.lcname", "div.lctgry a", "a[href*='dir.indiamart.com']"),
    product_link_selectors=("a.cardlinks", ".template7-product-name a"),
    next_page_selectors=('a[rel="next"]', "a.pgn-nxt", ".pagination a.next"),
    product_url_pattern=r"/proddetail/|/impcat/",
    category_url_pattern=r"dir\.indiamart\.com/[a-z\-]+/[a-z0-9\-]+\.html",
    specification_selectors=("dl.template7-isq-list", "table.specification", "table"),
    seller_selectors=(".template7-seller-name", "div.companyname", "p.cmp-nam"),
    location_selectors=(".template7-seller-location", "span.clg", "p.cityName"),
    max_depth=2,
    max_pages_per_category=10,
    max_products=1_500,
    defaults={"city": "Jaipur", "state": "Rajasthan"},
)

#: A worked example of the declarative form, and the template for adding a real site. It points at
#: nothing: filling in the URLs and confirming the terms is the whole of adding a new source.
GENERIC_TEMPLATE = SiteProfile(
    key="example-store",
    name="Example construction store (template)",
    base_url="https://example.invalid",
    start_urls=("https://example.invalid/collections/building-materials",),
    terms_reviewed=False,
    terms_note="Template profile. Replace the URLs and confirm the real site's terms.",
    category_link_selectors=("nav a", ".category-list a", "a[href*='/collections/']"),
    product_link_selectors=(".product-card a", "a[href*='/products/']"),
    product_url_pattern=r"/products?/",
    category_url_pattern=r"/(collections|category|c)/",
    specification_selectors=("table.specification", ".product-specs table", "dl"),
    seller_selectors=(".vendor", ".seller-name"),
    location_selectors=(".seller-location",),
    max_depth=3,
    max_pages_per_category=25,
    max_products=5_000,
)

PROFILES: dict[str, SiteProfile] = {
    INDIAMART.key: INDIAMART,
    GENERIC_TEMPLATE.key: GENERIC_TEMPLATE,
}

#: Profiles whose markup needs more than the structured-data reader.
_ADAPTERS: dict[str, type] = {
    INDIAMART.key: IndiaMartCatalogAdapter,
}


def available_sites() -> list[str]:
    return sorted(PROFILES)


def adapter_for(key: str, profile: SiteProfile | None = None) -> SiteAdapter:
    """The scraper for one site.

    An unknown key is an operator typo, not a runtime condition to absorb: a run that silently
    collected nothing because a site was misspelt looks exactly like one that was blocked.
    """
    resolved = profile or PROFILES.get(key.strip().lower())
    if resolved is None:
        raise ValueError(
            f"Unknown site: {key}. Known sites: {', '.join(available_sites())}")
    adapter = _ADAPTERS.get(resolved.key, GenericStructuredAdapter)
    return adapter(resolved)
