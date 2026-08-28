"""Persistence, submission and the consent gate around a catalogue run."""

import json
from decimal import Decimal

import httpx
import pytest
import respx

from avas_scraper.catalog.client import CatalogClient
from avas_scraper.catalog.crawler import CrawlResult, FailedUrl
from avas_scraper.catalog.product import NormalisedProduct
from avas_scraper.catalog.runner import selected_profiles
from avas_scraper.catalog.store import CatalogStore
from avas_scraper.config import Settings


def product(name: str, fingerprint: str, **overrides) -> NormalisedProduct:
    return NormalisedProduct(
        fingerprint=fingerprint.ljust(64, "0"),
        source_site="teststore",
        product_url=f"https://store.test/p/{fingerprint}",
        name=name,
        category="CEMENT_CONCRETE",
        price=Decimal("395"),
        raw={"jsonld": {"name": name}},
        **overrides)


def test_a_run_writes_the_raw_reading_beside_the_normalised_product(tmp_path):
    # A normaliser is only as good as today's rules. Without the raw rows, fixing a mapping means
    # crawling every source site again for data already fetched once.
    store = CatalogStore(tmp_path, "run-1")
    result = CrawlResult(site="teststore", products=[product("OPC 53 Cement", "a")])
    store.write_result(result)

    normalised = [json.loads(line) for line in
                  (tmp_path / "run-1" / "products.jsonl").read_text().splitlines()]
    raw = [json.loads(line) for line in
           (tmp_path / "run-1" / "raw.jsonl").read_text().splitlines()]

    assert normalised[0]["name"] == "OPC 53 Cement"
    # The payload lives in raw.jsonl alone; repeating it would double the run's size on disk.
    assert "raw" not in normalised[0]
    assert raw[0]["payload"]["jsonld"]["name"] == "OPC 53 Cement"
    assert raw[0]["fingerprint"] == normalised[0]["fingerprint"]


def test_failed_urls_are_written_so_a_run_can_be_retried(tmp_path):
    # A crawl that quietly returns fewer products looks exactly like a site that has fewer products.
    store = CatalogStore(tmp_path, "run-2")
    store.write_failures([
        FailedUrl("https://store.test/p/x", "product", "connection reset", "teststore"),
        FailedUrl("https://store.test/p/y", "product", "robots.txt: disallowed", "teststore"),
    ])
    failures = store.failed_urls()
    assert [failure["url"] for failure in failures] == \
        ["https://store.test/p/x", "https://store.test/p/y"]
    assert failures[0]["reason"] == "connection reset"


def test_a_lost_fingerprint_index_costs_an_update_not_a_duplicate(tmp_path):
    store = CatalogStore(tmp_path, "run-3")
    assert store.known_fingerprints() == set()
    store.remember([product("OPC 53 Cement", "a"), product("PPC Cement", "b")])
    assert len(CatalogStore(tmp_path, "run-4").known_fingerprints()) == 2


def test_an_interrupted_run_leaves_the_rest_of_its_failures_readable(tmp_path):
    store = CatalogStore(tmp_path, "run-5")
    store.write_failures([FailedUrl("https://store.test/p/x", "product", "timeout", "teststore")])
    with (tmp_path / "run-5" / "failures.jsonl").open("a") as handle:
        handle.write('{"url": "https://store.test/p/y", "sta')
    assert len(store.failed_urls()) == 1


@respx.mock
def test_products_are_submitted_in_batches_the_platform_will_accept():
    route = respx.post("http://api.test/api/v1/admin/catalog/products").mock(
        return_value=httpx.Response(202, json={"created": 2, "updated": 0, "rejected": 0,
                                               "rejections": []}))
    settings = Settings(api_base_url="http://api.test", api_token="token", catalog_batch_size=2)
    with CatalogClient(settings) as client:
        result = client.submit_all(
            [product(f"Cement {index}", chr(97 + index)) for index in range(4)], "run-1")

    assert route.call_count == 2
    assert result.created == 4
    body = json.loads(route.calls[0].request.content)
    assert body["collectorRunId"] == "run-1"
    assert len(body["products"]) == 2
    assert body["products"][0]["sourceSite"] == "teststore"


@respx.mock
def test_a_rejected_batch_is_recorded_rather_than_ending_the_run():
    # Fingerprints are stable, so the next run resubmits and the platform treats it as an update.
    respx.post("http://api.test/api/v1/admin/catalog/products").mock(
        return_value=httpx.Response(503, json={"message": "database unavailable"}))
    settings = Settings(api_base_url="http://api.test", api_token="token")
    with CatalogClient(settings) as client:
        result = client.submit_all([product("OPC 53 Cement", "a")], "run-1")

    assert result.accepted_count == 0
    assert result.failed_batches == [(1, "database unavailable")]


def test_a_dry_run_posts_nothing():
    settings = Settings(api_base_url="http://api.test", dry_run=True)
    with CatalogClient(settings) as client:
        # No respx mock is registered: any real request would fail the test.
        result = client.submit_all([product("OPC 53 Cement", "a")], "run-1")
    assert result.created == 1


def test_a_site_is_not_crawled_until_its_terms_have_been_reviewed():
    # Naming a site to crawl and confirming its terms are separate decisions on purpose.
    assert selected_profiles(Settings(catalog_sites=["indiamart"])) == []

    enabled = selected_profiles(Settings(catalog_sites=["indiamart"],
                                         catalog_terms_reviewed=["indiamart"]))
    assert [profile.key for profile in enabled] == ["indiamart"]
    assert enabled[0].terms_reviewed is True


def test_an_unknown_site_fails_the_run_rather_than_collecting_nothing():
    # A run that silently found nothing looks exactly like one that was blocked.
    with pytest.raises(ValueError, match="Unknown site"):
        selected_profiles(Settings(catalog_sites=["indiamrat"]))


def test_the_operators_budget_overrides_the_profiles_own():
    profiles = selected_profiles(Settings(
        catalog_sites=["indiamart"], catalog_terms_reviewed=["indiamart"],
        catalog_max_products_per_site=10, catalog_max_depth=1))
    assert profiles[0].max_products == 10
    assert profiles[0].max_depth == 1
    # Untouched settings leave the profile's own value alone.
    assert profiles[0].max_pages_per_category == 10


@respx.mock
def test_a_whole_run_crawls_stores_and_submits(tmp_path, monkeypatch):
    """The flow end to end: crawl, write to disk, then submit.

    The order is the point. The crawl is the expensive part and the part a site feels, so a
    platform that is down must not cost the site a second crawl - the stored run is resubmittable
    exactly as it stands.
    """
    from avas_scraper.catalog import runner as catalog_runner
    from avas_scraper.catalog.site import SiteProfile
    from tests.test_catalog_crawler import FakeFetcher, product_page

    profile = SiteProfile(
        key="teststore",
        name="Test store",
        base_url="https://store.test",
        start_urls=("https://store.test/c/building",),
        terms_reviewed=True,
        terms_note="Fixture site.",
        product_link_selectors=("a.product",),
        product_url_pattern=r"/p/",
        max_depth=0,
        max_pages_per_category=1,
        max_products=10)
    monkeypatch.setitem(catalog_runner.PROFILES, "teststore", profile)

    fetcher = FakeFetcher({
        "https://store.test/c/building":
            '<html><body><a class="product" href="/p/one">One</a></body></html>',
        "https://store.test/p/one": product_page("UltraTech OPC 53 Cement"),
    })
    route = respx.post("http://api.test/api/v1/admin/catalog/products").mock(
        return_value=httpx.Response(202, json={"created": 1, "updated": 0, "rejected": 0,
                                               "rejections": []}))

    settings = Settings(api_base_url="http://api.test", api_token="token",
                        catalog_sites=["teststore"], catalog_terms_reviewed=["teststore"],
                        catalog_output_dir=str(tmp_path))
    result = catalog_runner.run(settings, fetcher=fetcher)

    assert result.created == 1
    submitted = json.loads(route.calls[0].request.content)["products"][0]
    assert submitted["name"] == "UltraTech OPC 53 Cement"
    assert submitted["category"] == "CEMENT_CONCRETE"
    assert submitted["sourceCategoryPath"] == "Building Material > Cement"

    # Everything the run learned is on disk before anything was posted, and the summary records
    # what happened so a scheduled run leaves a trail.
    run_dir = next(path for path in tmp_path.iterdir() if path.is_dir())
    assert (run_dir / "products.jsonl").exists()
    assert (run_dir / "raw.jsonl").exists()
    summary = json.loads((run_dir / "summary.json").read_text())
    assert summary["collected"] == 1
    # The next run knows it has seen this product before.
    assert len(CatalogStore(tmp_path, "next").known_fingerprints()) == 1
