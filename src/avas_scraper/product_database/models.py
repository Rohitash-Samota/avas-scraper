"""Scraper-domain records.

``RawProduct`` is deliberately permissive about values but strict about keys: a site adapter may
return incomplete or poorly formatted public data without breaking a crawl, while a misspelled
field is rejected instead of silently disappearing.  ``Product`` contains source-independent
facts and ``Listing`` contains the price, seller and availability observed at one source URL.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, StringConstraints

from .taxonomy import ConstructionCategory, TaxonomyClassification

NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
RawScalar = str | int | float | Decimal
RawStructuredValue = str | list[Any] | dict[str, Any]


class DomainModel(BaseModel):
    """Shared, typo-safe Pydantic-v2 configuration for scraper-domain data."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class RawProduct(DomainModel):
    """One lossless product observation emitted by a site-specific adapter.

    Public pages are inconsistent, so every extracted product value is nullable.  Adapter-native
    short names such as ``name`` and ``product_url`` are accepted during validation; dumps always
    use the explicit canonical names below.  Unmodelled fields belong in ``additional_attributes``
    and lossless source payloads belong in ``raw_data``.
    """

    source: NonBlank
    product_page_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("product_page_url", "product_url"),
    )

    product_name: str | None = Field(
        default=None,
        validation_alias=AliasChoices("product_name", "name"),
    )
    product_category: str | None = Field(
        default=None,
        validation_alias=AliasChoices("product_category", "category"),
    )
    subcategory: str | None = None
    brand: str | None = None
    manufacturer: str | None = None
    product_description: str | None = Field(
        default=None,
        validation_alias=AliasChoices("product_description", "description"),
    )
    specifications: RawStructuredValue | None = None
    size_dimensions: str | None = None
    # Some adapters can extract these independently.  The normalizer combines them into
    # ``Product.size_dimensions`` without discarding either raw value.
    size: str | None = None
    dimensions: str | None = None
    material: str | None = None
    model: str | None = None
    sku: str | None = None
    product_code: str | None = None
    price: RawScalar | None = None
    discount_price: RawScalar | None = None
    currency: str | None = None
    unit_of_measurement: str | None = None
    minimum_order_quantity: RawScalar | None = None
    minimum_order_unit: str | None = None
    availability: str | bool | int | float | None = None
    stock_status: str | bool | int | float | None = None
    seller_name: str | None = Field(
        default=None,
        validation_alias=AliasChoices("seller_name", "seller"),
    )
    supplier_name: str | None = None
    supplier_location: str | None = None
    product_rating: RawScalar | None = Field(
        default=None,
        validation_alias=AliasChoices("product_rating", "rating"),
    )
    number_of_reviews: RawScalar | None = Field(
        default=None,
        validation_alias=AliasChoices("number_of_reviews", "review_count"),
    )
    product_images: list[str] | None = Field(
        default=None,
        validation_alias=AliasChoices("product_images", "images"),
    )
    manufacturer_details: RawStructuredValue | None = None
    technical_specifications: RawStructuredValue | None = None
    additional_attributes: dict[str, Any] | None = None

    # Crawl and response provenance are intentionally kept beside the unmodified observation.
    source_category_path: list[str] = Field(default_factory=list)
    construction_context: bool | None = None
    fetched_at: datetime | None = None
    response_status: int | None = None
    body_sha256: str | None = None
    raw_data: dict[str, Any] = Field(default_factory=dict)

    @property
    def product_url(self) -> str | None:
        """Compatibility spelling used by adapters and listing stores."""

        return self.product_page_url

    @property
    def name(self) -> str | None:
        return self.product_name

    @property
    def description(self) -> str | None:
        return self.product_description

    @property
    def images(self) -> list[str] | None:
        return self.product_images


class StockStatus(StrEnum):
    """Small common vocabulary; the source's original wording remains on ``Listing``."""

    IN_STOCK = "in_stock"
    OUT_OF_STOCK = "out_of_stock"
    LIMITED = "limited"
    PREORDER = "preorder"
    BACKORDER = "backorder"
    DISCONTINUED = "discontinued"
    UNKNOWN = "unknown"


class Product(DomainModel):
    """Normalized, source-independent construction product facts."""

    product_id: NonBlank
    name: str | None = None
    category: ConstructionCategory
    subcategory: str | None = None
    brand: str | None = None
    manufacturer: str | None = None
    description: str | None = None
    material: str | None = None
    size_dimensions: str | None = None
    model: str | None = None
    sku: str | None = None
    product_code: str | None = None
    specifications: RawStructuredValue | None = None
    technical_specifications: RawStructuredValue | None = None
    manufacturer_details: RawStructuredValue | None = None
    images: list[str] = Field(default_factory=list)
    additional_attributes: dict[str, Any] = Field(default_factory=dict)


# A descriptive alias for callers that prefer to make the raw/normalized distinction explicit.
NormalizedProduct = Product


class Listing(DomainModel):
    """Source- and seller-specific commercial facts observed at a product URL."""

    listing_id: NonBlank
    product_id: NonBlank
    source: NonBlank
    product_url: str | None = None
    seller_name: str | None = None
    supplier_name: str | None = None
    supplier_location: str | None = None
    price: Decimal | None = None
    discount_price: Decimal | None = None
    currency: str | None = None
    unit_of_measurement: str | None = None
    minimum_order_quantity: Decimal | None = None
    minimum_order_unit: str | None = None
    stock_status: StockStatus = StockStatus.UNKNOWN
    availability_text: str | None = None
    product_rating: Decimal | None = None
    number_of_reviews: int | None = None
    fetched_at: datetime | None = None

    @property
    def price_amount(self) -> Decimal | None:
        return self.price

    @property
    def observed_at(self) -> datetime | None:
        return self.fetched_at


class ProductRecord(DomainModel):
    """Complete result of normalizing one raw scrape observation."""

    raw: RawProduct
    product: Product
    listing: Listing
    classification: TaxonomyClassification
    warnings: list[str] = Field(default_factory=list)


# Alternative domain wording used by storage/reporting callers.
NormalizedObservation = ProductRecord


__all__ = [
    "DomainModel",
    "Listing",
    "NormalizedObservation",
    "NormalizedProduct",
    "Product",
    "ProductRecord",
    "RawProduct",
    "StockStatus",
]
