from types import SimpleNamespace

from avas_scraper.product_database.config import SourceConfig
from avas_scraper.product_database.pipeline import ConstructionProductPipeline
from avas_scraper.product_database.storage import SQLiteRepository


class FakeStats:
    def __init__(self) -> None:
        self.values: dict[str, object] = {}

    def inc_value(self, key: str, count: int | float = 1) -> None:
        self.values[key] = int(self.values.get(key, 0)) + count

    def get_value(self, key: str, default=None):
        return self.values.get(key, default)

    def get_stats(self) -> dict[str, object]:
        return dict(self.values)


def source_config() -> SourceConfig:
    return SourceConfig.model_validate(
        {
            "source_id": "pipeline-fixture",
            "display_name": "Pipeline Fixture",
            "start_urls": ["https://materials.example.test/building-materials"],
            "allowed_domains": ["materials.example.test"],
            "contact": "mailto:crawler@example.test",
            "compliance": {"terms_reviewed": True, "reviewed_at": "2026-08-27"},
            "default_currency": "INR",
            "start_urls_are_construction_categories": True,
            "selectors": {"product_links": [".product a"]},
        }
    )


def fake_spider() -> SimpleNamespace:
    crawler = SimpleNamespace(stats=FakeStats(), spider=None)
    spider = SimpleNamespace(
        source_config=source_config(),
        crawler=crawler,
    )
    crawler.spider = spider
    return spider


def full_raw_item() -> dict:
    return {
        "_kind": "raw_product",
        "source": "pipeline-fixture",
        "product_url": "https://materials.example.test/p/cement?utm_source=test&size=50kg",
        "fetched_at": "2026-08-27T10:00:00+00:00",
        "response_status": 200,
        "body_sha256": "a" * 64,
        "source_category_path": ["Building materials", "Cement"],
        "construction_context": True,
        "name": "BuildCo PPC Cement 43 Grade - 50 kg",
        "category": "Cement",
        "subcategory": "PPC cement",
        "brand": "BuildCo",
        "manufacturer": "BuildCo Industries",
        "description": "Portland pozzolana cement for masonry and concrete work.",
        "specifications": {"Pack size": "50 kg"},
        "technical_specifications": {"Grade": "43", "Standard": "IS 1489"},
        "size": "50 kg bag",
        "material": "Cement clinker and fly ash",
        "model": "PPC43",
        "sku": "BC-PPC43-50",
        "product_code": "PPC-43-50",
        "price": "MRP ₹450 / bag",
        "discount_price": "₹410",
        "unit_of_measurement": "bags",
        "minimum_order_quantity": "10 bags",
        "availability": "https://schema.org/InStock",
        "seller": "Jaipur Building Mart",
        "supplier_location": "Jaipur, Rajasthan",
        "rating": "4.6/5",
        "review_count": "87 reviews",
        "images": ["/media/front.jpg", "/media/front.jpg", "/media/side.jpg?utm_source=x"],
        "manufacturer_details": {"name": "BuildCo Industries", "country": "India"},
        "additional_attributes": {"colour": "Grey"},
        "raw_data": {"json_ld": {"@type": "Product"}},
    }


def test_pipeline_persists_raw_product_listing_and_observation(tmp_path) -> None:
    database = tmp_path / "construction.sqlite3"
    spider = fake_spider()
    pipeline = ConstructionProductPipeline(
        str(database), "run-pipeline-1", "crawl", crawler=spider.crawler
    )
    pipeline.open_spider()

    pipeline.process_item(full_raw_item())
    # The same URL/SKU in one run updates rather than duplicating the snapshot or listing.
    repeated = full_raw_item()
    repeated["discount_price"] = "₹405"
    pipeline.process_item(repeated)
    spider.crawler.stats.values["finish_reason"] = "finished"
    pipeline.close_spider()

    with SQLiteRepository(database) as repository:
        assert repository.counts() == {"products": 1, "listings": 1}
        run = repository.get_run("run-pipeline-1")
        records = repository.export_records("pipeline-fixture")
        search = repository.search_products("PPC cement BuildCo")

    assert run["status"] == "completed"
    assert run["raw_snapshot_count"] == 1
    assert len(records) == 1
    assert records[0]["raw"]["raw_data"] == {"json_ld": {"@type": "Product"}}
    assert records[0]["product"]["category"] == "cement_concrete_mortar"
    assert records[0]["product"]["sku"] == "BC-PPC43-50"
    assert records[0]["listing"]["price"] == "450"
    assert records[0]["listing"]["discount_price"] == "405"
    assert records[0]["listing"]["currency"] == "INR"
    assert records[0]["listing"]["unit_of_measurement"] == "bag"
    assert records[0]["listing"]["minimum_order_quantity"] == "10"
    assert records[0]["listing"]["stock_status"] == "in_stock"
    assert records[0]["listing"]["number_of_reviews"] == 87
    assert search[0]["name"].startswith("BuildCo PPC")
    assert spider.crawler.stats.values["avas/products_stored"] == 2


def test_pipeline_keeps_failures_retryable_and_resolves_them_on_success(tmp_path) -> None:
    database = tmp_path / "failures.sqlite3"
    spider = fake_spider()
    pipeline = ConstructionProductPipeline(
        str(database), "run-failures", "retry", crawler=spider.crawler
    )
    pipeline.open_spider()
    url = "https://materials.example.test/category/cement?page=2"

    pipeline.process_item(
        {
            "_kind": "failure",
            "source": "pipeline-fixture",
            "url": url,
            "stage": "discovery",
            "error": "HTTP 503",
            "status_code": 503,
            "attempts": 4,
            "retryable": True,
        },
    )
    assert pipeline.repository is not None
    assert pipeline.repository.pending_failures("pipeline-fixture")[0]["attempts"] == 4

    pipeline.process_item(
        {
            "_kind": "request_success",
            "source": "pipeline-fixture",
            "url": url,
            "stage": "discovery",
        },
    )
    assert pipeline.repository.pending_failures("pipeline-fixture") == []
    spider.crawler.stats.values["finish_reason"] = "finished"
    pipeline.close_spider()


def test_pipeline_skips_non_construction_products_and_logs_invalid_pages(tmp_path) -> None:
    database = tmp_path / "filter.sqlite3"
    spider = fake_spider()
    pipeline = ConstructionProductPipeline(
        str(database), "run-filter", "crawl", crawler=spider.crawler
    )
    pipeline.open_spider()

    pipeline.process_item(
        {
            "_kind": "raw_product",
            "source": "pipeline-fixture",
            "product_url": "https://materials.example.test/p/shirt",
            "name": "Blue cotton summer shirt",
            "description": "Casual clothing",
            "construction_context": False,
        },
    )
    pipeline.process_item(
        {
            "_kind": "raw_product",
            "source": "pipeline-fixture",
            "product_url": "https://materials.example.test/p/empty",
            "construction_context": True,
        },
    )

    assert pipeline.repository is not None
    assert pipeline.repository.counts() == {"products": 0, "listings": 0}
    invalid = pipeline.repository.pending_failures("pipeline-fixture", retryable_only=False)
    assert len(invalid) == 1
    assert invalid[0]["stage"] == "validation"
    assert invalid[0]["retryable"] is False
    assert spider.crawler.stats.values["avas/non_construction_products"] == 1
    assert spider.crawler.stats.values["avas/invalid_products"] == 1
    spider.crawler.stats.values["finish_reason"] = "finished"
    pipeline.close_spider()
