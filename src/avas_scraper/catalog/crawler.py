"""The shared crawl: category discovery, filtering, pagination, product detail, normalisation.

This is the pipeline every site goes through, and the reason adding a site is a profile rather than
a program. It walks the flow the specification describes:

    start URLs -> category discovery -> construction filter -> recursive category crawl
      -> pagination -> product URL discovery -> product detail -> validation
      -> normalisation -> de-duplication -> catalogue

Three things it deliberately will not do:

* It will not crawl a site whose terms have not been reviewed. robots.txt says what may be fetched;
  it does not say that collecting a catalogue is permitted, and one is not evidence of the other.
* It will not reach the network except through :class:`~avas_scraper.fetcher.Fetcher`, so robots.txt,
  per-host pacing and bounded retries apply to every request an adapter causes.
* It will not fail a run over one bad page. Every unreadable URL is recorded with its reason so it
  can be retried later, and the crawl continues.
"""

from __future__ import annotations

import logging
import time
from collections import deque
from dataclasses import dataclass, field

from ..fetcher import Fetcher, RobotsDisallowed
from .product import NormalisedProduct, canonical_url
from .site import CategoryPage, SiteAdapter
from .taxonomy import is_construction_related

log = logging.getLogger(__name__)


@dataclass
class FailedUrl:
    """One URL the crawl could not read, and why. Logged so it can be retried."""

    url: str
    stage: str
    reason: str
    site: str


@dataclass
class CrawlResult:
    """What one site's crawl produced."""

    site: str
    products: list[NormalisedProduct] = field(default_factory=list)
    #: Fingerprint -> position in :attr:`products`, so a second reading of one product replaces
    #: the first rather than appending beside it.
    index: dict[str, int] = field(default_factory=dict)
    failures: list[FailedUrl] = field(default_factory=list)
    categories_visited: int = 0
    listing_pages_read: int = 0
    detail_pages_read: int = 0
    skipped_non_construction: int = 0
    duplicates_dropped: int = 0

    def summary(self) -> str:
        return (f"{self.site}: {len(self.products)} product(s) from "
                f"{self.categories_visited} category page(s) and {self.detail_pages_read} detail "
                f"page(s); {self.duplicates_dropped} duplicate(s), "
                f"{self.skipped_non_construction} non-construction, {len(self.failures)} failure(s)")


class Crawler:
    """Runs one site adapter to completion, or to its budget, whichever comes first."""

    def __init__(self, adapter: SiteAdapter, fetcher: Fetcher, follow_details: bool = True) -> None:
        self.adapter = adapter
        self.profile = adapter.profile
        self.fetcher = fetcher
        self.follow_details = follow_details

    def crawl(self) -> CrawlResult:
        profile = self.profile
        result = CrawlResult(site=profile.key)
        if not profile.terms_reviewed:
            # Refused rather than warned about. A warning in a log is not a decision anyone made.
            raise PermissionError(
                f"{profile.key} has not been marked terms_reviewed. Confirm the site's terms of "
                f"service permit automated catalogue collection, then enable it explicitly.")

        frontier: deque[CategoryPage] = deque(self.adapter.seed_categories())
        seen_categories: set[str] = set()
        seen_products: set[str] = set()

        while frontier:
            if len(result.products) >= profile.max_products:
                log.info("%s: reached the %s product budget", profile.key, profile.max_products)
                break
            page = frontier.popleft()
            key = canonical_url(page.url)
            if key in seen_categories:
                continue
            seen_categories.add(key)

            html = self._read(page.url, "category", result)
            if html is None:
                continue
            result.categories_visited += 1

            # Deeper categories first, so the frontier is filtered before it is walked. Declining to
            # follow a link costs nothing; crawling a consumer-electronics tree and discarding it
            # afterwards costs the site's bandwidth.
            if page.depth < profile.max_depth:
                for url, label in self._safe(self.adapter.category_links, (html, page),
                                             page.url, "category-links", result, default=[]):
                    if canonical_url(url) in seen_categories:
                        continue
                    if label and not is_construction_related(label, url):
                        result.skipped_non_construction += 1
                        log.debug("%s: not following %r (not construction)", profile.key, label)
                        continue
                    frontier.append(page.child(url, label))

            self._read_listing(page, html, result, seen_products)

        log.info(result.summary())
        return result

    # --- listing pages ---------------------------------------------------------------------

    def _read_listing(self, page: CategoryPage, html: str, result: CrawlResult,
                      seen_products: set[str]) -> None:
        """Walks every page of one category's listing, following pagination."""
        profile = self.profile
        current_url = page.url
        current_html = html

        for page_number in range(1, profile.max_pages_per_category + 1):
            result.listing_pages_read += 1
            current_page = CategoryPage(url=current_url, path=page.path, depth=page.depth)

            # A site whose cards already carry the product is read from the listing: for a directory
            # of forty products that is one request rather than forty-one.
            from_listing = self._safe(
                getattr(self.adapter, "listing_products", _no_listing_products),
                (current_html, current_page),
                current_url, "listing-products", result, default=[]) or []
            for product in from_listing:
                self._accept(product, result)
                # A card that already carried a full product has told us what its detail page
                # would; marking it read is what turns forty-one requests into one.
                if not getattr(self.adapter, "needs_detail", _false)(product):
                    seen_products.add(canonical_url(product.product_url))

            if self.follow_details:
                links = self._safe(self.adapter.product_links, (current_html, current_page),
                                   current_url, "product-links", result, default=[]) or []
                for url in links:
                    if len(result.products) >= profile.max_products:
                        break
                    key = canonical_url(url)
                    if key in seen_products:
                        continue
                    seen_products.add(key)
                    self._read_detail(url, current_page, result)

            if len(result.products) >= profile.max_products:
                return

            next_url = self._safe(self.adapter.next_page, (current_html, current_url),
                                  current_url, "pagination", result, default=None)
            if not next_url or canonical_url(next_url) == canonical_url(current_url):
                return
            if page_number == profile.max_pages_per_category:
                log.info("%s: stopping at page %s of %s", profile.key, page_number, current_url)
                return

            if profile.extra_delay_seconds > 0:
                time.sleep(profile.extra_delay_seconds)
            next_html = self._read(next_url, "pagination", result)
            if next_html is None:
                return
            current_url, current_html = next_url, next_html

    def _read_detail(self, url: str, page: CategoryPage, result: CrawlResult) -> None:
        html = self._read(url, "product", result)
        if html is None:
            return
        result.detail_pages_read += 1
        product = self._safe(self.adapter.parse_product, (html, url, page),
                             url, "parse", result, default=None)
        if product is None:
            # Not a failure: a page that cannot be read into a product is skipped rather than
            # guessed at, which is what keeps a markup change a yield problem and not a data one.
            result.skipped_non_construction += 1
            return
        self._accept(product, result)

    def _accept(self, product: NormalisedProduct, result: CrawlResult) -> None:
        """De-duplicates within the run, keeping the fuller reading of a product.

        The same product legitimately arrives twice: once from the listing card that advertised it
        and once from its detail page. Keeping whichever says more is what makes the card shortcut
        safe — a card can be read cheaply without capping what the catalogue ends up holding.
        """
        position = result.index.get(product.fingerprint)
        if position is None:
            result.index[product.fingerprint] = len(result.products)
            result.products.append(product)
            return
        result.duplicates_dropped += 1
        if product.fact_count() > result.products[position].fact_count():
            result.products[position] = product

    # --- plumbing ---------------------------------------------------------------------------

    def _read(self, url: str, stage: str, result: CrawlResult) -> str | None:
        """One fetch, with every failure recorded rather than raised."""
        try:
            if self.profile.extra_delay_seconds > 0:
                time.sleep(self.profile.extra_delay_seconds)
            response = self.fetcher.get(url)
            return response.text
        except RobotsDisallowed as error:
            log.info("%s: %s", self.profile.key, error)
            result.failures.append(FailedUrl(url, stage, f"robots.txt: {error}", self.profile.key))
        except Exception as error:  # noqa: BLE001 - one bad URL must not end the crawl
            log.warning("%s: could not read %s (%s)", self.profile.key, url, error)
            result.failures.append(FailedUrl(url, stage, str(error), self.profile.key))
        return None

    def _safe(self, action, args: tuple, url: str, stage: str, result: CrawlResult, default):
        """Runs one adapter call, recording a failure instead of ending the crawl.

        Adapters parse third-party markup, so an exception from one is an expected outcome of the
        site changing rather than a bug to abort on.
        """
        try:
            return action(*args)
        except Exception as error:  # noqa: BLE001 - adapters read markup that is not a contract
            log.warning("%s: %s failed on %s (%s)", self.profile.key, stage, url, error)
            result.failures.append(FailedUrl(url, stage, str(error), self.profile.key))
            return default


def _no_listing_products(*_args, **_kwargs) -> list:
    """Stand-in for an adapter that reads no products from listing pages."""
    return []


def _false(*_args, **_kwargs) -> bool:
    return False
