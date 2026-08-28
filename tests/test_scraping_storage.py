from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from avas_scraper.product_database.storage import SQLiteRepository


class DumpModel:
    """Small Pydantic-shaped test double that verifies JSON-mode dumping."""

    def __init__(self, **values: Any) -> None:
        self.values = values
        self.dump_modes: list[str] = []

    def model_dump(self, *, mode: str) -> dict[str, Any]:
        self.dump_modes.append(mode)
        return self.values


def product_record(
    *,
    fetched_at: datetime | None = None,
    price: Decimal = Decimal("430.50"),
    description: str = "Autoclaved aerated concrete masonry block",
) -> tuple[DumpModel, DumpModel, DumpModel]:
    observed_at = fetched_at or datetime(2026, 8, 20, 6, 30, tzinfo=UTC)
    raw = DumpModel(
        source="example-build",
        product_name="Ultra AAC Block",
        product_page_url="https://shop.example.com/p/aac-01?utm_source=newsletter",
        fetched_at=observed_at,
        response_status=200,
        body_sha256="a" * 64,
        raw_data={"unmapped": {"coverage": "12.5 sq ft", "colours": ["grey"]}},
    )
    product = DumpModel(
        product_id="product-aac-01",
        name="Ultra AAC Block",
        category="Masonry",
        subcategory="AAC blocks",
        brand="BuildCo",
        manufacturer="BuildCo Materials Ltd",
        description=description,
        material="AAC",
        size_dimensions="600 x 200 x 100 mm",
        model="Ultra 100",
        sku="AAC-100",
        product_code="BC-AAC-100",
        specifications={"compressive_strength_mpa": Decimal("4.5")},
        technical_specifications={"standard": "IS 2185 (Part 3)"},
        manufacturer_details={"country": "India"},
        images=["https://img.example.com/aac-01.webp"],
        additional_attributes={"fire_rating_hours": 4, "nested": {"source_key": True}},
    )
    listing = DumpModel(
        listing_id="listing-example-aac-01",
        product_id="product-aac-01",
        source="example-build",
        product_url="https://shop.example.com/p/aac-01?utm_source=newsletter",
        seller_name="Example Building Store",
        supplier_name="Example Supply Pvt Ltd",
        supplier_location="Jaipur, Rajasthan",
        price=price,
        discount_price=Decimal("399.00"),
        currency="INR",
        unit_of_measurement="piece",
        minimum_order_quantity=Decimal("100"),
        minimum_order_unit="piece",
        stock_status="in_stock",
        availability_text="Ships in 2 days",
        product_rating=Decimal("4.6"),
        number_of_reviews=37,
        fetched_at=observed_at,
        source_only_attribute={"delivery_radius_km": 80},
    )
    return raw, product, listing


def test_schema_pragmas_and_run_lifecycle(tmp_path: Any) -> None:
    database = tmp_path / "catalogue.sqlite3"
    with SQLiteRepository(database) as repository:
        tables = {
            row[0]
            for row in repository.connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert {
            "scrape_runs",
            "raw_product_snapshots",
            "products",
            "listings",
            "listing_observations",
            "failed_urls",
        } <= tables
        assert repository.connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert repository.connection.execute("PRAGMA busy_timeout").fetchone()[0] == 5_000
        assert repository.connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"

        metadata = DumpModel(crawl_reason="scheduled", seeds=["/materials"])
        run_id = repository.begin_run(
            "example-build",
            run_id="run-fixed",
            metadata=metadata,
            started_at=datetime(2026, 8, 20, tzinfo=UTC),
        )
        assert run_id == "run-fixed"
        assert metadata.dump_modes == ["json"]
        assert repository.get_run(run_id)["status"] == "running"

        finished = repository.finish_run(
            run_id,
            metadata={"worker": "scraper-1"},
            finished_at=datetime(2026, 8, 20, 1, tzinfo=UTC),
        )
        assert finished["status"] == "completed"
        assert finished["metadata"] == {
            "crawl_reason": "scheduled",
            "seeds": ["/materials"],
            "worker": "scraper-1",
        }
        assert finished["product_count"] == 0

    with pytest.raises(RuntimeError, match="closed"):
        repository.product_count()


def test_save_is_lossless_transactional_and_idempotent(tmp_path: Any) -> None:
    repository = SQLiteRepository(tmp_path / "products.sqlite3")
    run_id = repository.begin_run("example-build", run_id="run-1")
    raw, product, listing = product_record()

    identifiers = repository.save_observation(raw, product, listing, run_id)
    assert identifiers == {
        "snapshot_id": identifiers["snapshot_id"],
        "product_id": "product-aac-01",
        "listing_id": "listing-example-aac-01",
        "observation_id": identifiers["observation_id"],
    }
    assert raw.dump_modes == product.dump_modes == listing.dump_modes == ["json"]
    assert repository.counts() == {"products": 1, "listings": 1}

    updated_raw, updated_product, updated_listing = product_record(
        fetched_at=datetime(2026, 8, 21, 6, 30, tzinfo=UTC),
        price=Decimal("425.25"),
        description="High-strength AAC masonry block",
    )
    repeated = repository.save_observation(updated_raw, updated_product, updated_listing, run_id)
    assert repeated == identifiers
    assert repository.connection.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 1
    assert repository.connection.execute("SELECT COUNT(*) FROM listings").fetchone()[0] == 1
    assert repository.connection.execute("SELECT COUNT(*) FROM raw_product_snapshots").fetchone()[0] == 1
    assert repository.connection.execute("SELECT COUNT(*) FROM listing_observations").fetchone()[0] == 1

    stored_product = repository.connection.execute(
        "SELECT * FROM products WHERE product_id = ?", ("product-aac-01",)
    ).fetchone()
    payload = json.loads(stored_product["payload_json"])
    assert payload["additional_attributes"]["nested"] == {"source_key": True}
    assert payload["specifications"]["compressive_strength_mpa"] == "4.5"
    assert stored_product["first_seen_at"].startswith("2026-08-20")
    assert stored_product["last_seen_at"].startswith("2026-08-21")

    stored_listing = repository.connection.execute(
        "SELECT * FROM listings WHERE listing_id = ?", ("listing-example-aac-01",)
    ).fetchone()
    assert stored_listing["price_amount"] == 425.25
    assert json.loads(stored_listing["payload_json"])["source_only_attribute"] == {"delivery_radius_km": 80}

    exported = repository.export_records()
    assert len(exported) == 1
    assert exported[0]["raw"]["raw_data"]["unmapped"]["coverage"] == "12.5 sq ft"
    assert exported[0]["product"]["description"] == "High-strength AAC masonry block"
    assert exported[0]["listing"]["price"] == "425.25"
    assert repository.search_products("AAC masonry")[0]["product_id"] == "product-aac-01"

    finished = repository.finish_run(run_id)
    assert (finished["raw_snapshot_count"], finished["product_count"], finished["listing_count"]) == (
        1,
        1,
        1,
    )


def test_history_spans_runs_while_current_rows_are_deduplicated(tmp_path: Any) -> None:
    repository = SQLiteRepository(tmp_path / "history.sqlite3")
    first_run = repository.begin_run("example-build", run_id="run-1")
    raw, product, listing = product_record()
    first = repository.save_observation(raw, product, listing, first_run)

    second_run = repository.begin_run("example-build", run_id="run-2")
    raw, product, listing = product_record(
        fetched_at=datetime(2026, 8, 22, 6, 30, tzinfo=UTC), price=Decimal("410")
    )
    second = repository.save_observation(raw, product, listing, second_run)

    assert first["product_id"] == second["product_id"]
    assert first["listing_id"] == second["listing_id"]
    assert first["snapshot_id"] != second["snapshot_id"]
    assert first["observation_id"] != second["observation_id"]
    assert repository.product_count(run_id=first_run) == 1
    assert repository.listing_count(run_id=second_run) == 1
    assert repository.connection.execute("SELECT COUNT(*) FROM listing_observations").fetchone()[0] == 2


def test_stable_fallback_ids_deduplicate_namespaces_by_sku_and_canonical_url(tmp_path: Any) -> None:
    repository = SQLiteRepository(tmp_path / "derived.sqlite3")
    run_id = repository.begin_run("supplier")
    raw = SimpleNamespace(
        source="supplier",
        product_name="TMT Bar Fe 550",
        product_page_url="HTTPS://EXAMPLE.COM/bar/550?utm_campaign=one&diameter=12",
        fetched_at="2026-08-20T00:00:00Z",
        private_value="retained",
    )
    product = SimpleNamespace(
        name="TMT Bar Fe 550", brand="SteelCo", sku="FE550-12", category="Structural steel"
    )
    listing = SimpleNamespace(
        source="supplier",
        product_url="https://example.com/bar/550?diameter=12&utm_campaign=two",
        seller_name="Steel Supplier",
        price="62.00",
        currency="INR",
    )

    first = repository.save_observation(raw, product, listing, run_id)
    second = repository.save_observation(raw, product, listing, run_id)
    assert first == second
    assert first["product_id"].startswith("prd_")
    assert first["listing_id"].startswith("lst_")
    assert repository.count_products() == repository.count_listings() == 1
    exported = repository.export_records("supplier")[0]
    assert exported["raw"]["private_value"] == "retained"
    assert exported["product"]["product_id"] == first["product_id"]
    assert exported["listing"]["listing_id"] == first["listing_id"]


def test_failed_urls_accumulate_attempts_and_can_be_resolved(tmp_path: Any) -> None:
    repository = SQLiteRepository(tmp_path / "failures.sqlite3")
    failure_id = repository.record_failure(
        "supplier",
        "https://example.com/materials?page=8&utm_source=initial",
        "pagination",
        "timed out",
    )
    assert (
        repository.record_failure(
            "supplier",
            "https://example.com/materials?utm_source=retry&page=8",
            "pagination",
            "service unavailable",
            status_code=503,
            attempts=2,
        )
        == failure_id
    )
    repository.record_failure(
        "supplier",
        "https://example.com/private",
        "detail",
        "authentication required",
        status_code=401,
        retryable=False,
    )

    pending = repository.pending_failures("supplier")
    assert len(pending) == 1
    assert pending[0]["attempts"] == 3
    assert pending[0]["status_code"] == 503
    assert pending[0]["retryable"] is True
    assert len(repository.pending_failures("supplier", retryable_only=False)) == 2
    assert repository.resolve_failure("supplier", "https://example.com/materials?page=8", "pagination") == 1
    assert repository.pending_failures("supplier") == []
    assert repository.resolve_failure("supplier", "https://example.com/does-not-exist") == 0


def test_unknown_run_and_mismatched_product_do_not_partially_write(tmp_path: Any) -> None:
    repository = SQLiteRepository(tmp_path / "atomic.sqlite3")
    raw, product, listing = product_record()
    with pytest.raises(KeyError, match="unknown scrape run"):
        repository.save_observation(raw, product, listing, "missing")
    assert repository.counts() == {"products": 0, "listings": 0}

    run_id = repository.begin_run("example-build")
    listing.values["product_id"] = "different-product"
    with pytest.raises(ValueError, match="must match"):
        repository.save_observation(raw, product, listing, run_id)
    assert repository.counts() == {"products": 0, "listings": 0}


def test_begin_and_finish_validate_run_identity(tmp_path: Any) -> None:
    repository = SQLiteRepository(tmp_path / "runs.sqlite3")
    repository.begin_run("first", run_id="shared")
    assert repository.begin_run("first", run_id="shared") == "shared"
    with pytest.raises(ValueError, match="another source"):
        repository.begin_run("second", run_id="shared")
    with pytest.raises(KeyError, match="unknown scrape run"):
        repository.finish_run("missing")
