from datetime import UTC, datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError

from avas_scraper.product_database.identity import canonicalize_url, listing_identity, product_identity
from avas_scraper.product_database.models import RawProduct, StockStatus
from avas_scraper.product_database.normalize import (
    normalize_currency,
    normalize_moq,
    normalize_price,
    normalize_rating,
    normalize_raw_product,
    normalize_review_count,
    normalize_stock_status,
    normalize_unit,
    normalize_whitespace,
)
from avas_scraper.product_database.taxonomy import (
    TAXONOMY_VERSION,
    ConstructionCategory,
    classify_construction_product,
    is_construction_product,
)


def test_raw_product_accepts_adapter_names_but_rejects_untracked_fields() -> None:
    raw = RawProduct.model_validate(
        {
            "source": "merchant",
            "product_url": "https://example.test/p/1",
            "name": None,
            "description": None,
            "seller": None,
            "rating": None,
            "review_count": None,
            "images": None,
        }
    )
    assert raw.product_page_url == "https://example.test/p/1"
    assert raw.product_name is None
    assert raw.source_category_path == []
    assert raw.raw_data == {}

    with pytest.raises(ValidationError):
        RawProduct(source="merchant", misspelled_sku="X")  # type: ignore[call-arg]


def test_mutable_raw_defaults_are_not_shared() -> None:
    first = RawProduct(source="a")
    second = RawProduct(source="b")
    first.source_category_path.append("Cement")
    first.raw_data["page"] = 1
    assert second.source_category_path == []
    assert second.raw_data == {}


@pytest.mark.parametrize(
    ("haystack", "category"),
    [
        ("OPC 53 Portland cement", ConstructionCategory.CEMENT_CONCRETE_MORTAR),
        ("AAC blocks", ConstructionCategory.BRICKS_BLOCKS_STONE),
        ("washed M-sand", ConstructionCategory.SAND_AGGREGATES_RAW_MATERIALS),
        ("Fe500 TMT bars", ConstructionCategory.STEEL_METAL_PRODUCTS),
        ("vitrified floor tiles", ConstructionCategory.TILES_FLOORING_CLADDING),
        ("polymer tile adhesive", ConstructionCategory.PAINTS_ADHESIVES_CHEMICALS),
        ("PVC electrical conduit pipe", ConstructionCategory.ELECTRICAL_LIGHTING),
        ("CPVC elbow pipe fitting", ConstructionCategory.PLUMBING_SANITARYWARE),
        ("toughened architectural glass", ConstructionCategory.DOORS_WINDOWS_GLASS_HARDWARE),
        ("18 mm marine plywood", ConstructionCategory.WOOD_BOARDS_LAMINATES),
        ("12.5 mm gypsum board", ConstructionCategory.ROOFING_INSULATION_GYPSUM),
        ("electric concrete vibrator", ConstructionCategory.TOOLS_MACHINERY_SAFETY),
    ],
)
def test_taxonomy_spans_construction_categories(haystack: str, category: ConstructionCategory) -> None:
    result = classify_construction_product(haystack)
    assert result.taxonomy_version == TAXONOMY_VERSION
    assert result.category is category
    assert result.construction_related
    assert result.evidence
    assert Decimal("0") <= result.confidence <= Decimal("1")


@pytest.mark.parametrize(
    "description",
    ["cement grey shirt", "Tile tracker", "steel bottle", "pipe tobacco", "board game"],
)
def test_taxonomy_avoids_obvious_non_construction_context(description: str) -> None:
    assert not is_construction_product(description)


def test_construction_context_is_evidenced_other_category_not_a_global_catch_all() -> None:
    unmatched = classify_construction_product("organic breakfast cereal")
    contextual = classify_construction_product({"name": "special item", "construction_context": True})
    assert unmatched.category is ConstructionCategory.NOT_CONSTRUCTION
    assert contextual.category is ConstructionCategory.OTHER_CONSTRUCTION
    assert contextual.evidence[0].field == "construction_context"


def test_scalar_normalizers_cover_marketplace_formats_without_float_math() -> None:
    assert normalize_whitespace("  Ready\n mix\u00a0 concrete ") == "Ready mix concrete"
    assert normalize_price("₹ 1,25,000.50 / bag") == Decimal("125000.50")
    assert normalize_price("1.25 lakh") == Decimal("125000")
    assert normalize_price("Contact for price") is None
    assert normalize_currency(None, "Rs. 450 / bag") == "INR"
    assert normalize_unit("Pieces") == "piece"
    assert normalize_unit("sq. ft.") == "ft2"
    assert normalize_moq("MOQ: 2.5 tonnes") == (Decimal("2.5"), "tonne")
    assert normalize_stock_status("not in stock") is StockStatus.OUT_OF_STOCK
    assert normalize_stock_status("https://schema.org/InStock") is StockStatus.IN_STOCK
    assert normalize_rating("8 out of 10") == Decimal("4")
    assert normalize_rating("90%") == Decimal("4.5")
    assert normalize_review_count("1.2K reviews") == 1200


def test_normalization_separates_product_from_listing_and_preserves_raw() -> None:
    observed = datetime(2026, 8, 27, 8, 0, tzinfo=UTC)
    raw = RawProduct.model_validate(
        {
            "source": "supplier-one",
            "product_url": "https://EXAMPLE.test/p/cement?variant=50kg&utm_source=mail#reviews",
            "name": "  Acme   OPC 53 Cement ",
            "category": "Cement",
            "brand": "Acme",
            "sku": " OPC-53 ",
            "price": "₹450 / bag",
            "discount_price": "₹425",
            "minimum_order_quantity": "10 bags",
            "availability": "Only 3 left",
            "seller": " Build Mart ",
            "rating": "4.5/5",
            "review_count": "2,345 reviews",
            "images": ["/images/a.jpg?utm_campaign=x", "/images/a.jpg"],
            "fetched_at": observed,
            "raw_data": {"original_price": "₹450 / bag"},
        }
    )
    record = normalize_raw_product(raw)

    assert record.raw.price == "₹450 / bag"
    assert record.raw.raw_data == {"original_price": "₹450 / bag"}
    assert record.product.name == "Acme OPC 53 Cement"
    assert record.product.category is ConstructionCategory.CEMENT_CONCRETE_MORTAR
    assert record.product.images == ["https://example.test/images/a.jpg"]
    assert record.listing.product_id == record.product.product_id
    assert record.listing.product_url == "https://example.test/p/cement?variant=50kg"
    assert record.listing.price == Decimal("450")
    assert record.listing.discount_price == Decimal("425")
    assert record.listing.currency == "INR"
    assert record.listing.unit_of_measurement == "bag"
    assert record.listing.minimum_order_quantity == Decimal("10")
    assert record.listing.minimum_order_unit == "bag"
    assert record.listing.stock_status is StockStatus.LIMITED
    assert record.listing.number_of_reviews == 2345
    assert record.listing.fetched_at == observed


def test_identity_is_repeatable_and_uses_strong_code_precedence() -> None:
    first = product_identity(
        brand=" Acme ",
        sku="ABC-123",
        name="Old display name",
        specifications={"Grade": "53", "Weight": "50 kg"},
    )
    second = product_identity(
        brand="acme",
        sku="abc-123",
        name="Renamed product",
        specifications={"Weight": "50 kg", "Grade": "53"},
    )
    assert first == second
    assert first.startswith("prd_")
    assert product_identity(brand="Acme", sku="ABC-124") != first


def test_canonical_url_drops_tracking_but_keeps_variant_and_listing_seller() -> None:
    left = "HTTPS://Shop.Example:443/p?a=1&variant=red&utm_source=email&gclid=x#details"
    right = "https://shop.example/p?variant=red&a=1"
    blue = "https://shop.example/p?a=1&variant=blue"
    assert canonicalize_url(left) == canonicalize_url(right)
    assert canonicalize_url(left) != canonicalize_url(blue)
    assert listing_identity("shop", left, "Seller A") == listing_identity("SHOP", right, "seller a")
    assert listing_identity("shop", left, "Seller A") != listing_identity("shop", right, "Seller B")
