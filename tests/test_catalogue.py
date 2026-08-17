"""Covers the part of the collector that decides *what* to price and *in what terms*.

The failure these guard against is the quiet one: a row that is collected, sanity-checked, approved
by an administrator, and then never priced from because its unit or category does not match what a
quantity takeoff asks for. Nothing in the AVAS admin queue shows that; the estimate simply falls
back to the blended per-square-foot allowance and reports 70% confidence.
"""

from datetime import date
from decimal import Decimal

import pytest

from avas_scraper.catalogue import BY_CODE, CATALOGUE, select
from avas_scraper.config import Settings
from avas_scraper.models import PriceObservation, normalise_rate
from avas_scraper.runner import default_sources, sanitise
from avas_scraper.sources.indiamart import IndiaMartSource

# Every category and unit a quantity takeoff can ask for. Evidence outside this vocabulary is
# unreachable however good the price is.
TAKEOFF_UNITS = {"BAG", "KG", "EACH", "CU_FT", "SQ_FT", "POINT", "PACKAGE", "LS", "MONTH", "LITRE"}
TAKEOFF_CATEGORIES = {
    "CEMENT", "STEEL", "MASONRY", "AGGREGATE", "CIVIL_LABOUR", "FLOORING", "PAINT",
    "FINISH_LABOUR", "ELECTRICAL", "PLUMBING", "KITCHEN_BATHROOM", "DOORS_WINDOWS",
    "PROFESSIONAL_SERVICES", "WATERPROOFING", "EXTERNAL_SITE_WORKS", "PRELIMINARIES",
}


def test_every_material_is_expressed_in_terms_a_takeoff_can_match():
    for material in CATALOGUE:
        assert material.category in TAKEOFF_CATEGORIES, material.code
        assert material.unit in TAKEOFF_UNITS, material.code
        assert material.item_type in {"MATERIAL", "LABOUR", "PACKAGE", "SERVICE"}, material.code
        assert material.floor < material.ceiling, material.code


def test_the_catalogue_covers_the_costly_lines_of_an_estimate():
    covered = {material.category for material in CATALOGUE}
    # The lines that carry most of a house's cost. Anything missing here is a line every customer
    # sees quoted from the administrator's allowance rather than from market evidence.
    assert {"CEMENT", "STEEL", "MASONRY", "AGGREGATE", "FLOORING", "PAINT",
            "ELECTRICAL", "PLUMBING", "DOORS_WINDOWS", "KITCHEN_BATHROOM"} <= covered


def test_selecting_an_unknown_material_is_an_error_rather_than_an_empty_run():
    with pytest.raises(ValueError, match="CEMNT"):
        select(["CEMNT"])
    assert select(["cement"]) == [BY_CODE["CEMENT"]]
    assert select([]) == list(CATALOGUE)


def test_a_per_thousand_listing_is_restated_as_the_per_piece_rate_a_takeoff_asks_for():
    assert normalise_rate(Decimal("7200"), "1000_NOS", "EACH") == Decimal("7.2000")
    # Spelling differences need no arithmetic.
    assert normalise_rate(Decimal("7.20"), "PIECE", "EACH") == Decimal("7.20")
    assert normalise_rate(Decimal("380"), "BAG", "BAG") == Decimal("380")
    # Cubic feet and cubic metres are different measurements, not two spellings of one.
    assert normalise_rate(Decimal("60"), "CUM", "CU_FT") is None


def test_the_brick_directory_files_a_per_piece_rate_and_keeps_the_listing_wording():
    html = """
    <html><body><div class="card">
      <p class="prd-name">Red Clay Bricks</p>
      <p class="price">₹ 7,200 / 1000 Pieces</p>
      <div class="companyname">Jaipur Brick Traders</div>
    </div></body></html>
    """
    source = IndiaMartSource("https://dir.indiamart.com/jaipur/bricks.html", city="Jaipur",
                             material=BY_CODE["MASONRY_BRICK"])

    observations = source.parse(html, date(2026, 8, 16))

    assert len(observations) == 1
    row = observations[0]
    assert row.unit == "EACH"
    assert row.unit_price == Decimal("7.2000")
    assert row.category == "MASONRY"
    # A reviewer approving ₹7.20 has to be able to see it was advertised at ₹7,200 per thousand.
    assert "7,200" in (row.specification or "")


def test_each_material_is_judged_against_its_own_plausible_range():
    settings = Settings(materials=["CEMENT", "MASONRY_BRICK"])
    rows = [
        observation("Cement OPC 53", "CEMENT", "BAG", "380"),
        observation("Cement OPC 53 mispriced", "CEMENT", "BAG", "7"),
        observation("Red clay brick", "MASONRY", "EACH", "8"),
        observation("Red clay brick mispriced", "MASONRY", "EACH", "7200"),
    ]

    kept = sanitise(settings, rows)

    assert [row.item_name for row in kept] == ["Cement OPC 53", "Red clay brick"]


def test_one_busy_directory_cannot_crowd_out_every_other_material():
    settings = Settings(materials=["FLOORING_TILE", "CEMENT"], max_observations_per_material=2)
    rows = [observation(f"Tile {index}", "FLOORING", "SQ_FT", str(60 + index)) for index in range(6)]
    rows.append(observation("Cement OPC 53", "CEMENT", "BAG", "380"))

    kept = sanitise(settings, rows)

    assert sum(1 for row in kept if row.category == "FLOORING") == 2
    assert any(row.category == "CEMENT" for row in kept)


def test_a_run_reads_every_material_in_every_configured_city():
    settings = Settings(cities=["Jaipur", "Udaipur"], materials=["CEMENT", "STEEL"])

    sources = default_sources(settings)

    urls = {source.url for source in sources}
    assert urls == {
        "https://dir.indiamart.com/jaipur/cement.html",
        "https://dir.indiamart.com/jaipur/tmt-bars.html",
        "https://dir.indiamart.com/udaipur/cement.html",
        "https://dir.indiamart.com/udaipur/tmt-bars.html",
    }


def observation(name: str, category: str, unit: str, price: str) -> PriceObservation:
    return PriceObservation(
        item_name=name,
        category=category,
        city="Jaipur",
        unit=unit,
        unit_price=Decimal(price),
        observed_on=date(2026, 8, 16),
        source="TEST",
        source_url="https://example.test/listing",
    )
