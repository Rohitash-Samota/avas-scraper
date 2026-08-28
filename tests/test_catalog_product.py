"""Identity, parsing and the ingest contract for a collected product."""

from decimal import Decimal

from avas_scraper.catalog.product import (
    NormalisedProduct,
    absolute_images,
    canonical_url,
    fingerprint,
    parse_minimum_order,
    parse_price_unit,
    parse_rating,
    parse_review_count,
)


def test_tracking_parameters_do_not_change_a_product_identity():
    # Left in, the same product fingerprints differently on every crawl and the catalogue fills
    # with duplicates of itself.
    plain = "https://example.com/p/brick-9x4?id=7"
    tracked = "https://Example.com/p/brick-9x4/?id=7&utm_source=news&gclid=abc#reviews"
    assert canonical_url(tracked) == plain
    assert fingerprint("shop", tracked) == fingerprint("shop", plain)


def test_a_meaningful_query_parameter_is_kept():
    # Plenty of sites carry the product id in the query. Stripping it collapses a catalogue to one row.
    assert fingerprint("shop", "https://x.com/p?id=1") != fingerprint("shop", "https://x.com/p?id=2")


def test_the_same_url_on_two_sites_is_two_products():
    assert fingerprint("site-a", "https://x.com/p/1") != fingerprint("site-b", "https://x.com/p/1")


def test_a_sku_identifies_a_product_only_when_the_url_cannot():
    # Some sites route every product through one handler, differing only in session-scoped query
    # parameters. There the SKU is the only stable identity available.
    root = "https://example.com/"
    assert fingerprint("shop", root, "SKU-1") != fingerprint("shop", root, "SKU-2")
    # Where the URL has a path of its own, it is what identifies the product.
    assert fingerprint("shop", "https://example.com/p/1", "SKU-1") == \
        fingerprint("shop", "https://example.com/p/1", "SKU-2")


def test_ratings_and_review_counts_are_read_from_the_wording_sites_use():
    assert parse_rating("4.3 out of 5") == Decimal("4.3")
    assert parse_rating("4.3/5") == Decimal("4.3")
    assert parse_rating("4.3") == Decimal("4.3")
    assert parse_review_count("1,204 ratings") == 1204
    assert parse_review_count("87 reviews") == 87


def test_an_absent_or_impossible_rating_reads_as_absent():
    # A parser that raised would turn "this page had no reviews" into "this page could not be read".
    assert parse_rating(None) is None
    assert parse_rating("Not rated yet") is None
    assert parse_rating("9.5") is None
    assert parse_review_count("no reviews") is None


def test_the_unit_a_price_is_quoted_in_is_kept_in_the_sites_own_words():
    assert parse_price_unit("₹ 7,200 / 1000 Pieces") == "1000 Pieces"
    assert parse_price_unit("₹ 7.80 / Piece") == "Piece"
    assert parse_price_unit("₹340 per bag") == "bag"
    # "₹500/-" quotes no unit at all, and inventing one would be worse than recording none.
    assert parse_price_unit("Rs 500/-") is None
    assert parse_price_unit("₹340") is None


def test_a_minimum_order_is_read_with_its_unit():
    assert parse_minimum_order("Minimum Order Quantity: 1000 Piece") == (Decimal("1000"), "Piece")
    assert parse_minimum_order("MOQ 20 Bags") == (Decimal("20"), "Bags")
    assert parse_minimum_order("Sold individually") == (None, None)


def test_images_are_absolute_deduplicated_and_keep_the_pages_order():
    # The first image is the one the listing leads with; a UI showing a random one looks broken.
    resolved = absolute_images(
        ["/img/a.jpg", "https://cdn.example.com/b.jpg", "/img/a.jpg", "data:image/gif;base64,AA"],
        "https://example.com/p/1")
    assert resolved == ["https://example.com/img/a.jpg", "https://cdn.example.com/b.jpg"]


def test_the_ingest_body_omits_fields_the_listing_never_published():
    # Sending nulls would have the platform overwrite a field an earlier, fuller run filled in.
    product = NormalisedProduct(
        fingerprint="f" * 64,
        source_site="shop",
        product_url="https://example.com/p/1",
        name="OPC 53 Cement",
        category="CEMENT_CONCRETE",
        price=Decimal("395"),
    )
    body = product.to_ingest()
    assert body["name"] == "OPC 53 Cement"
    assert body["price"] == "395"
    assert "brand" not in body
    assert "rating" not in body
    assert "specifications" not in body


def test_a_fuller_reading_of_a_product_outscores_a_thinner_one():
    # This is what lets a listing card be read cheaply without capping what the catalogue holds:
    # the detail page's fuller reading replaces it.
    thin = NormalisedProduct(fingerprint="a" * 64, source_site="s",
                             product_url="https://x.com/p/1", name="Cement")
    full = NormalisedProduct(fingerprint="a" * 64, source_site="s",
                             product_url="https://x.com/p/1", name="Cement",
                             price=Decimal("395"), brand="UltraTech", sku="UT-1",
                             description="OPC 53 grade", unit="Bag")
    assert full.fact_count() > thin.fact_count()
