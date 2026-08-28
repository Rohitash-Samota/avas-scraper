import json
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError
from scrapy import Request
from scrapy.crawler import Crawler
from scrapy.http import HtmlResponse
from scrapy.settings import Settings
from scrapy.spiders import Spider
from scrapy.statscollectors import MemoryStatsCollector

from avas_scraper.product_database.adapter import GenericSiteAdapter, access_restriction_reason
from avas_scraper.product_database.config import SourceConfig
from avas_scraper.product_database.middlewares import PoliteRetryMiddleware, retry_after_seconds
from avas_scraper.product_database.spider import GenericConstructionSpider, canonical_request_url


def source_config(**overrides) -> SourceConfig:
    payload = {
        "source_id": "fixture-supply",
        "display_name": "Fixture Supply",
        "start_urls": ["https://shop.example.test/catalog"],
        "allowed_domains": ["shop.example.test"],
        "contact": "mailto:data@example.test",
        "compliance": {
            "terms_reviewed": True,
            "terms_url": "https://shop.example.test/terms",
            "reviewed_at": "2026-08-27",
        },
        "default_currency": "INR",
        "selectors": {
            "category_links": ["nav.categories a"],
            "product_links": ["article.product a.details"],
            "pagination_links": ["nav.pagination a"],
            "breadcrumbs": ["nav.breadcrumbs a::text"],
            "fields": {
                "name": "h1::text",
                "price": ".list-price::text",
                "discount_price": ".sale-price::text",
                "unit_of_measurement": ".uom::text",
                "minimum_order_quantity": ".moq::text",
                "supplier_location": ".supplier-location::text",
                "custom_finish": ".finish::text",
                "images": {"query": ".gallery img::attr(src)", "multiple": True},
            },
            "specification_tables": [
                {"row": "table.specs tr", "name": "th::text", "value": "td::text"},
            ],
        },
    }
    payload.update(overrides)
    return SourceConfig.model_validate(payload)


def html_response(url: str, body: str, *, meta: dict | None = None, status: int = 200) -> HtmlResponse:
    request = Request(url, meta=meta or {})
    return HtmlResponse(
        url=url,
        request=request,
        body=body.encode(),
        encoding="utf-8",
        status=status,
        headers={"Content-Type": "text/html; charset=utf-8", "X-Fixture": "yes"},
    )


def test_source_config_requires_explicit_scope_and_terms_review() -> None:
    config = source_config(compliance={"terms_reviewed": False})
    with pytest.raises(ValueError, match="disabled until"):
        config.validate_for_crawl()

    with pytest.raises(ValidationError, match="outside allowed_domains"):
        source_config(start_urls=["https://outside.example/catalog"])

    with pytest.raises(ValidationError, match="robots_obey must remain true"):
        source_config(compliance={"terms_reviewed": True, "robots_obey": False})


def test_adapter_discovers_recursive_categories_products_and_pagination() -> None:
    response = html_response(
        "https://shop.example.test/catalog",
        """
        <nav class="categories">
          <a href="/catalog/cement">Cement &amp; mortar</a>
          <a href="/catalog/clothes">Clothes</a>
        </nav>
        <article class="product"><a class="details" href="/p/ppc-cement?utm_source=x">PPC Cement</a></article>
        <nav class="pagination"><a href="?page=2">2</a></nav>
        <a rel="next" href="?page=2">Next</a>
        """,
    )

    discovery = GenericSiteAdapter(source_config()).discover(response)

    assert [(link.url, link.label) for link in discovery.categories] == [
        ("https://shop.example.test/catalog/cement", "Cement & mortar"),
        ("https://shop.example.test/catalog/clothes", "Clothes"),
    ]
    assert discovery.products[0].url.endswith("/p/ppc-cement?utm_source=x")
    assert [link.url for link in discovery.pagination] == ["https://shop.example.test/catalog?page=2"]


def test_adapter_combines_json_ld_dom_fields_specs_and_unknown_attributes() -> None:
    product = {
        "@context": "https://schema.org",
        "@type": "Product",
        "name": "Schema Cement",
        "description": "Low heat Portland pozzolana cement",
        "sku": "CEM-43-50",
        "brand": {"@type": "Brand", "name": "BuildCo"},
        "manufacturer": {"@type": "Organization", "name": "BuildCo Industries"},
        "material": "Portland cement clinker and fly ash",
        "image": ["/img/front.jpg", "https://cdn.example.test/back.jpg"],
        "category": "Cement",
        "additionalProperty": [{"@type": "PropertyValue", "name": "Grade", "value": "43"}],
        "offers": {
            "@type": "Offer",
            "price": "410",
            "priceCurrency": "INR",
            "availability": "https://schema.org/InStock",
            "seller": {
                "@type": "Organization",
                "name": "Jaipur Building Mart",
                "address": {"addressLocality": "Jaipur", "addressRegion": "Rajasthan"},
            },
        },
        "aggregateRating": {"ratingValue": "4.6", "reviewCount": "87"},
    }
    response = html_response(
        "https://shop.example.test/p/ppc-cement",
        f"""
        <html><head>
          <link rel="canonical" href="/p/ppc-cement" />
          <script type="application/ld+json">{json.dumps(product)}</script>
        </head><body>
          <nav class="breadcrumbs"><a>Building materials</a><a>Cement</a></nav>
          <h1>BuildCo PPC Cement, 50 kg</h1>
          <span class="list-price">MRP ₹450</span><span class="sale-price">₹410 / bag</span>
          <span class="uom">bag</span><span class="moq">10 bags</span>
          <span class="supplier-location">Jaipur, Rajasthan</span>
          <span class="finish">Grey</span>
          <div class="gallery"><img src="/img/front.jpg"><img src="/img/side.jpg"></div>
          <table class="specs">
            <tr><th>Compressive strength</th><td>43 MPa</td></tr>
            <tr><th>Pack size</th><td>50 kg</td></tr>
          </table>
        </body></html>
        """,
    )

    raw = GenericSiteAdapter(source_config()).parse_product(
        response,
        inherited_category_path=["Fallback"],
        construction_context=True,
    )

    assert raw["name"] == "BuildCo PPC Cement, 50 kg"
    assert raw["brand"] == "BuildCo"
    assert raw["sku"] == "CEM-43-50"
    assert raw["price"] == "MRP ₹450"
    assert raw["discount_price"] == "₹410 / bag"
    assert raw["seller"] == "Jaipur Building Mart"
    assert raw["source_category_path"] == ["Building materials", "Cement"]
    assert raw["images"] == [
        "https://shop.example.test/img/front.jpg",
        "https://shop.example.test/img/side.jpg",
    ]
    assert raw["specifications"] == {
        "Compressive strength": "43 MPa",
        "Pack size": "50 kg",
        "custom_finish": "Grey",
    }
    assert raw["technical_specifications"] == {"Grade": "43"}
    assert raw["additional_attributes"] == {"Grade": "43", "custom_finish": "Grey"}
    assert raw["body_sha256"]
    assert raw["response_status"] == 200
    assert raw["raw_data"]["response_headers"]["X-Fixture"] == ["yes"]


def test_challenge_pages_are_detected_without_attempting_a_bypass() -> None:
    response = html_response(
        "https://shop.example.test/p/cement",
        '<html><title>Just a moment...</title><form id="challenge-form">Verify you are human</form></html>',
    )
    assert "challenge" in (access_restriction_reason(response) or "")


def test_url_canonicalization_preserves_variants_but_drops_tracking() -> None:
    assert canonical_request_url(
        "HTTPS://SHOP.EXAMPLE.TEST:443/p/tile?size=600x600&utm_campaign=x&color=ivory#reviews"
    ) == "https://shop.example.test/p/tile?color=ivory&size=600x600"
    assert canonical_request_url(
        "https://shop.example.test/cement?page=2&sort=price",
        keep_query_parameters=["page"],
    ) == "https://shop.example.test/cement?page=2"


def test_spider_filters_category_graph_and_propagates_construction_context() -> None:
    config = source_config(category_probe_depth=0)
    spider = GenericConstructionSpider(source_config=config, run_id="run-1")
    response = html_response(
        config.start_urls[0],
        """
        <nav class="categories">
          <a href="/catalog/cement">Cement</a><a href="/catalog/shirts">Shirts</a>
        </nav>
        <article class="product"><a class="details" href="/p/tmt">16 mm TMT steel bar</a></article>
        <article class="product"><a class="details" href="/p/shirt">Cotton shirt</a></article>
        <nav class="pagination"><a href="?page=2">Next</a></nav>
        """,
        meta={
            "source": config.source_id,
            "stage": "discovery",
            "category_path": [],
            "construction_context": False,
            "discovery_depth": 0,
        },
    )

    output = list(spider.parse_discovery(response))
    requests = [item for item in output if isinstance(item, Request)]

    assert any(request.url.endswith("/catalog/cement") for request in requests)
    assert not any(request.url.endswith("/catalog/shirts") for request in requests)
    assert any(
        request.url.endswith("/p/tmt") and request.callback == spider.parse_product
        for request in requests
    )
    assert not any(request.url.endswith("/p/shirt") for request in requests)
    cement = next(request for request in requests if request.url.endswith("/catalog/cement"))
    assert cement.meta["construction_context"] is True
    assert cement.meta["category_path"] == ["Cement"]
    assert output[0]["_kind"] == "request_success"


def test_retry_after_supports_seconds_and_http_dates() -> None:
    assert retry_after_seconds("17") == 17
    assert retry_after_seconds(
        "Wed, 27 Aug 2026 12:00:10 GMT",
        now=datetime(2026, 8, 27, 12, 0, tzinfo=UTC),
    ) == 10
    assert retry_after_seconds("invalid") is None


def test_retry_middleware_retries_transient_status_with_current_scrapy_contract() -> None:
    crawler = Crawler(
        Spider,
        Settings(
            {
                "RETRY_TIMES": 2,
                "RETRY_HTTP_CODES": [429, 503],
                "AVAS_RETRY_BACKOFF_BASE": 0,
                "AVAS_RETRY_BACKOFF_MAX": 0,
            }
        ),
    )
    crawler.spider = Spider.from_crawler(crawler, name="retry-fixture")
    crawler._stats = MemoryStatsCollector(crawler)
    middleware = PoliteRetryMiddleware.from_crawler(crawler)
    request = Request("https://shop.example.test/catalog")
    response = HtmlResponse(
        url=request.url,
        request=request,
        status=429,
        body=b"slow down",
        headers={"Retry-After": "0"},
    )

    retried = middleware.process_response(request, response)

    assert isinstance(retried, Request)
    assert retried.meta["retry_times"] == 1
    assert retried.dont_filter is True
    assert crawler.stats.get_value("retry/count") == 1
