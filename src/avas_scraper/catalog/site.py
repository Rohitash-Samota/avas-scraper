"""What a site-specific scraper has to provide, and the declarative shortcut for most of them.

Adding a construction-material site should be a configuration change, not a new crawler. The common
pipeline — category discovery, construction filtering, recursive crawling, pagination, product
discovery, detail parsing, validation, normalisation, de-duplication — lives in
:mod:`avas_scraper.catalog.crawler` and never varies. What varies is where the links are, and that
is what :class:`SiteProfile` describes.

A site whose markup defeats the declarative form implements :class:`SiteAdapter` instead and still
reuses everything else. :mod:`avas_scraper.catalog.sites.indiamart` is that case.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from .product import NormalisedProduct


@dataclass(frozen=True)
class CategoryPage:
    """One page of a site's category tree that the crawl intends to read."""

    url: str
    #: The site's own wording for this category, deepest last.
    path: tuple[str, ...] = ()
    depth: int = 0

    def label(self) -> str:
        return " > ".join(self.path) if self.path else self.url

    def child(self, url: str, name: str | None) -> CategoryPage:
        return CategoryPage(
            url=url,
            path=self.path + ((name,) if name else ()),
            depth=self.depth + 1,
        )


@dataclass(frozen=True)
class SiteProfile:
    """Everything the generic crawler needs to read one site.

    ``terms_reviewed`` is not a formality. robots.txt says what a crawler may fetch; it says nothing
    about whether the site's terms permit collecting its catalogue, and those are different
    questions. A profile that has not had that answered is refused by the crawler rather than
    crawled with a warning, because a warning in a log is not a decision anybody made.
    """

    key: str
    name: str
    base_url: str
    #: Where category discovery starts — usually a sitemap-ish index or the top category page.
    start_urls: tuple[str, ...]

    #: Whether an operator has confirmed this site's terms of service permit automated collection.
    terms_reviewed: bool = False
    #: What they checked and when. Read by a human, not by code.
    terms_note: str = ""

    # --- link discovery -------------------------------------------------------------------
    category_link_selectors: tuple[str, ...] = ("a",)
    product_link_selectors: tuple[str, ...] = ()
    next_page_selectors: tuple[str, ...] = (
        'a[rel="next"]', "a.next", ".pagination a.next", 'link[rel="next"]',
    )

    #: A URL matching this is a product detail page. Used when the site gives product links no
    #: distinguishing class, which is most of them.
    product_url_pattern: str | None = None
    #: A URL matching this is worth following as a category.
    category_url_pattern: str | None = None
    #: A URL matching this is never followed, whatever else says otherwise.
    exclude_url_pattern: str | None = (
        r"/(cart|checkout|login|signin|register|account|wishlist|compare|help|support|blog|"
        r"careers|privacy|terms|contact)\b"
    )

    # --- detail-page reading --------------------------------------------------------------
    specification_selectors: tuple[str, ...] = ()
    seller_selectors: tuple[str, ...] = ()
    location_selectors: tuple[str, ...] = ()

    # --- crawl budget ---------------------------------------------------------------------
    max_depth: int = 3
    max_pages_per_category: int = 20
    max_products: int = 2_000
    #: Extra per-request delay for this site specifically, on top of the global one.
    extra_delay_seconds: float = 0.0

    #: Fixed attributes added to every product from this site, e.g. a default city.
    defaults: dict[str, str] = field(default_factory=dict)

    def matches_product(self, url: str) -> bool:
        return bool(self.product_url_pattern and re.search(self.product_url_pattern, url, re.IGNORECASE))

    def matches_category(self, url: str) -> bool:
        return bool(self.category_url_pattern and re.search(self.category_url_pattern, url, re.IGNORECASE))

    def is_excluded(self, url: str) -> bool:
        return bool(self.exclude_url_pattern and re.search(self.exclude_url_pattern, url, re.IGNORECASE))


@runtime_checkable
class SiteAdapter(Protocol):
    """One site's reading of its own pages. Everything else is the shared pipeline.

    An adapter never touches the network directly: it is handed HTML that the crawler fetched
    through the polite :class:`~avas_scraper.fetcher.Fetcher`, which is what stops a site-specific
    scraper from quietly opting out of robots.txt or of the request pacing.
    """

    profile: SiteProfile

    def seed_categories(self) -> list[CategoryPage]:
        """Where this site's crawl begins."""

    def category_links(self, html: str, page: CategoryPage) -> list[tuple[str, str | None]]:
        """Deeper category URLs on this page, each with its own label where the markup gives one."""

    def product_links(self, html: str, page: CategoryPage) -> list[str]:
        """Product detail URLs on this listing page."""

    def next_page(self, html: str, page_url: str) -> str | None:
        """The next page of this listing, or ``None`` when it is the last."""

    def parse_product(self, html: str, product_url: str, page: CategoryPage) -> NormalisedProduct | None:
        """One product detail page, or ``None`` when the page cannot be read.

        Returning ``None`` is the correct outcome for an unreadable page. Guessing at a product's
        fields to avoid a gap produces a catalogue that is confidently wrong, which is worse than
        one with a known hole in it.
        """
