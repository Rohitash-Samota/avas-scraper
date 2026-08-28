import json
from urllib.parse import urlsplit

from scrapy.http import HtmlResponse, Request

import avas_scraper.product_database.settings as scraper_settings
from avas_scraper.product_database.cli import _run_crawler
from avas_scraper.product_database.config import SourceConfig
from avas_scraper.product_database.storage import SQLiteRepository


class FixtureCatalogueMiddleware:
    """Serve a complete fake website at the downloader boundary; CI never opens a socket."""

    requests: list[str] = []

    def process_request(self, request: Request):
        parts = urlsplit(request.url)
        key = f"{parts.path}?{parts.query}" if parts.query else parts.path
        type(self).requests.append(key)
        if key == "/robots.txt":
            return self._response(request, "User-agent: *\nAllow: /\n", "text/plain")
        if key == "/catalog":
            return self._response(
                request,
                '<nav class="categories"><a href="/catalog/cement">Cement and mortar</a>'
                '<a href="/catalog/clothing">Clothing</a></nav>',
            )
        if key == "/catalog/cement":
            return self._response(
                request,
                '<nav class="breadcrumbs"><a>Cement</a></nav>'
                '<article class="product"><a href="/p/ppc">BuildCo PPC cement</a></article>'
                '<nav class="pagination"><a href="/catalog/cement?page=2">Next</a></nav>',
            )
        if key == "/catalog/cement?page=2":
            return self._response(
                request,
                '<nav class="breadcrumbs"><a>Cement</a></nav>'
                '<article class="product"><a href="/p/ppc?utm_source=duplicate">PPC cement</a></article>'
                '<article class="product"><a href="/p/mortar">Repair mortar</a></article>'
                '<nav class="pagination"><a href="/catalog/cement">Previous</a></nav>',
            )
        if key == "/p/ppc":
            return self._product(
                request,
                {
                    "@context": "https://schema.org",
                    "@type": "Product",
                    "name": "BuildCo PPC Cement 50 kg",
                    "sku": "PPC-50",
                    "brand": {"name": "BuildCo"},
                    "description": "Portland pozzolana cement for masonry and concrete.",
                    "offers": {
                        "price": "410",
                        "priceCurrency": "INR",
                        "availability": "https://schema.org/InStock",
                    },
                },
            )
        if key == "/p/mortar":
            return self._product(
                request,
                {
                    "@context": "https://schema.org",
                    "@type": "Product",
                    "name": "BuildCo Polymer Repair Mortar 20 kg",
                    "sku": "MORTAR-20",
                    "brand": {"name": "BuildCo"},
                    "description": "Ready-to-use repair mortar for concrete surfaces.",
                    "offers": {"price": "780", "priceCurrency": "INR"},
                },
            )
        return self._response(request, "not found", status=404)

    @classmethod
    def _product(cls, request: Request, product: dict) -> HtmlResponse:
        body = (
            '<html><nav class="breadcrumbs"><a>Building materials</a><a>Cement</a></nav>'
            f'<script type="application/ld+json">{json.dumps(product)}</script>'
            f'<h1>{product["name"]}</h1></html>'
        )
        return cls._response(request, body)

    @staticmethod
    def _response(
        request: Request,
        body: str,
        content_type: str = "text/html",
        status: int = 200,
    ) -> HtmlResponse:
        return HtmlResponse(
            request=request,
            url=request.url,
            body=body.encode(),
            encoding="utf-8",
            status=status,
            headers={"Content-Type": f"{content_type}; charset=utf-8"},
        )


def test_full_crawl_recurses_paginates_obeys_robots_and_deduplicates(tmp_path, monkeypatch) -> None:
    FixtureCatalogueMiddleware.requests = []
    database = tmp_path / "catalogue.sqlite3"
    config = SourceConfig.model_validate(
        {
            "source_id": "local-fixture",
            "display_name": "Local Fixture Catalogue",
            "start_urls": ["https://fixture.example.test/catalog"],
            "allowed_domains": ["fixture.example.test"],
            "contact": "mailto:crawler@example.test",
            "compliance": {"terms_reviewed": True, "reviewed_at": "2026-08-27"},
            "delay_seconds": 0.25,
            "category_probe_depth": 0,
            "selectors": {
                "category_links": ["nav.categories a"],
                "product_links": ["article.product a"],
                "pagination_links": ["nav.pagination a"],
                "breadcrumbs": ["nav.breadcrumbs a::text"],
                "fields": {"name": "h1::text"},
            },
        }
    )
    real_settings = scraper_settings.crawler_settings

    def offline_settings(*args, **kwargs):
        result = real_settings(*args, **kwargs)
        result["DOWNLOADER_MIDDLEWARES"][
            f"{__name__}.FixtureCatalogueMiddleware"
        ] = 200
        return result

    monkeypatch.setattr(scraper_settings, "crawler_settings", offline_settings)
    run_id, result = _run_crawler(
        config,
        database=str(database),
        mode="crawl",
        log_level="ERROR",
    )

    with SQLiteRepository(database) as repository:
        records = repository.export_records("local-fixture")
        assert repository.counts("local-fixture") == {"products": 2, "listings": 2}
        assert repository.pending_failures("local-fixture", retryable_only=False) == []

    assert result["status"] == "completed"
    assert result["raw_snapshot_count"] == 2
    assert result["product_count"] == 2
    assert run_id.startswith("crawl_")
    assert "/robots.txt" in FixtureCatalogueMiddleware.requests
    assert "/catalog/cement?page=2" in FixtureCatalogueMiddleware.requests
    assert "/catalog/clothing" not in FixtureCatalogueMiddleware.requests
    # The tracked duplicate canonicalizes to /p/ppc and Scrapy's request fingerprint visits it once.
    assert FixtureCatalogueMiddleware.requests.count("/p/ppc") == 1
    assert {record["product"]["sku"] for record in records} == {"PPC-50", "MORTAR-20"}
