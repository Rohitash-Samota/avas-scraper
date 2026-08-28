"""The filter that decides what a crawl collects, and what it declines to follow."""

from avas_scraper.catalog.sites.registry import PROFILES
from avas_scraper.catalog.taxonomy import (
    CATEGORY_KEYWORDS,
    classify,
    is_construction_related,
    is_excluded,
)


def test_a_site_breadcrumb_outweighs_words_in_the_product_name():
    # "Cement mixer machine" contains "cement", but the site filed it under machinery and that is
    # the stronger signal. Reading the name first puts machinery in the cement aisle.
    result = classify("Tools & Machinery > Concrete Mixers", "Cement Mixer Machine")
    assert result.category == "TOOLS_EQUIPMENT"


def test_the_longest_keyword_wins_within_one_text():
    # "wash basin" is plumbing. Matching the shorter "ceramic" would file it under tiles.
    assert classify("Ceramic Wash Basin, wall mounted").category == "PLUMBING_SANITARY"


def test_consumer_goods_are_declined_before_a_page_is_fetched():
    # General marketplaces put building material a few links from electronics. A crawl that cannot
    # say no here returns a catalogue that is mostly not construction.
    assert not is_construction_related("Mobile Phones > Redmi Note")
    assert not is_construction_related("Men's Footwear")
    assert is_excluded("Buy Grocery Atta 10kg") == "grocery"


def test_every_named_family_is_reachable_from_ordinary_listing_wording():
    expected = {
        "OPC 53 Grade Cement Bag": "CEMENT_CONCRETE",
        "AAC Block 600x200x100 mm": "MASONRY",
        "River Sand per CFT": "AGGREGATE",
        "TMT Bar Fe500D 12mm": "STEEL_METAL",
        "Vitrified Floor Tile 600x600": "TILES_STONE",
        "Interior Emulsion Paint 20 Litre": "PAINT_CHEMICALS",
        "2.5 sq mm Copper Wire": "ELECTRICAL",
        "CPVC Pipe 25mm SDR11": "PLUMBING_SANITARY",
        "Flush Door with Frame": "DOORS_WINDOWS",
        "Marine Plywood 19mm": "WOOD_PANELS",
        "Gypsum False Ceiling Board": "ROOFING_INSULATION",
        "Safety Helmet with chin strap": "TOOLS_EQUIPMENT",
    }
    for name, category in expected.items():
        assert classify(name).category == category, name


def test_an_unrecognised_construction_product_is_kept_rather_than_dropped():
    # The crawl already decided the page was worth reading. A blank category would be a row no
    # search ever returns; GENERAL_CONSTRUCTION keeps it findable.
    result = classify("Assorted site consumables")
    assert result.category == "GENERAL_CONSTRUCTION"
    assert result.construction is True


def test_the_classifier_reports_what_decided_it():
    # A wrong classification has to be traceable to a rule rather than to "the classifier".
    assert classify("UltraTech OPC 53 Cement").matched == "cement"
    assert classify("Redmi Mobile Phone").matched == "mobile phone"


def test_the_taxonomy_matches_the_platform_vocabulary():
    # The collector sends these codes verbatim. A code the platform does not know is re-derived
    # server-side, so a drift here degrades quietly rather than failing loudly - which is exactly
    # why it is asserted.
    platform_codes = {
        "CEMENT_CONCRETE", "MASONRY", "AGGREGATE", "STEEL_METAL", "TILES_STONE",
        "PAINT_CHEMICALS", "ELECTRICAL", "PLUMBING_SANITARY", "DOORS_WINDOWS", "WOOD_PANELS",
        "ROOFING_INSULATION", "TOOLS_EQUIPMENT", "GENERAL_CONSTRUCTION",
    }
    assert set(CATEGORY_KEYWORDS) == platform_codes


def test_no_site_ships_pre_consented():
    # Enabling a site is an operator's decision after reading its terms, not a default the
    # repository makes on their behalf.
    for key, profile in PROFILES.items():
        assert profile.terms_reviewed is False, key
        assert profile.terms_note, key
