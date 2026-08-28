"""The construction taxonomy every collected product is filed under.

Codes here are the same strings as ``ConstructionCategory`` on the platform. That is a real coupling
and it is the point: the collector sends a category it derived, the server accepts it when it
recognises it and re-derives one when it does not, so a collector running ahead of a platform
deploy degrades to server-side classification instead of writing rows nothing can search.

Two lexicons do the work. :data:`CATEGORY_KEYWORDS` decides *which* construction family a product
belongs to. :data:`EXCLUDED_KEYWORDS` decides whether it is construction at all — which matters far
more than it sounds, because most of the sites worth crawling are general marketplaces where
"Building Material" sits three clicks from "Mobile Phones", and a crawler that follows every link
returns a catalogue of t-shirts.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

#: Category code -> the words that mean it. Ordered longest-match-wins at classification time, so
#: "wash basin" is read as plumbing rather than "basin" losing to a shorter match elsewhere.
CATEGORY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "CEMENT_CONCRETE": (
        "cement", "concrete", "mortar", "ready mix", "readymix", "ready-mix", "rmc", "opc", "ppc",
        "psc", "white cement", "grout", "screed", "plaster mix", "dry mix", "cement bag",
    ),
    "MASONRY": (
        "brick", "block", "aac", "clc", "fly ash", "flyash", "hollow block", "solid block",
        "paver", "paving block", "kerb", "boundary stone", "masonry", "cladding stone",
    ),
    "AGGREGATE": (
        "sand", "aggregate", "gravel", "grit", "ballast", "crusher", "stone dust", "murram",
        "m sand", "river sand", "boulder", "kapchi", "coarse aggregate", "fine aggregate",
    ),
    "STEEL_METAL": (
        "steel", "tmt", "rebar", "reinforcement bar", "binding wire", "girder", "ms angle",
        "ms channel", "beam", "purlin", "ms pipe", "gi pipe", "structural steel", "iron",
        "metal sheet", "wire mesh", "weld mesh", "chequered plate", "scaffold pipe",
    ),
    "TILES_STONE": (
        "tile", "vitrified", "ceramic tile", "marble", "granite", "flooring", "wall cladding",
        "mosaic", "kota stone", "sandstone", "quartz", "skirting", "terrazzo", "wooden flooring",
    ),
    "PAINT_CHEMICALS": (
        "paint", "primer", "emulsion", "enamel", "distemper", "wall putty", "putty",
        "waterproofing", "waterproof", "adhesive", "sealant", "epoxy", "admixture",
        "construction chemical", "bond coat", "curing compound", "silicone", "varnish", "thinner",
        "tile adhesive",
    ),
    "ELECTRICAL": (
        "electrical", "wire", "cable", "switch", "socket", "mcb", "rccb", "distribution board",
        "conduit", "light", "lamp", "led", "luminaire", "ceiling fan", "inverter", "energy meter",
        "busbar", "switchgear", "modular switch",
    ),
    "PLUMBING_SANITARY": (
        "plumbing", "cpvc", "upvc", "pvc pipe", "sanitary", "sanitaryware", "washbasin",
        "wash basin", "water closet", "faucet", "bib tap", "valve", "water tank", "cistern",
        "shower", "drainage", "floor trap", "bib cock", "urinal", "kitchen sink", "health faucet",
    ),
    "DOORS_WINDOWS": (
        "door", "window", "glass", "glazing", "aluminium", "aluminum", "hinge", "door lock",
        "handle", "hardware", "door frame", "shutter", "railing", "grill", "mosquito mesh",
        "louver", "chaukhat", "upvc window", "flush door",
    ),
    "WOOD_PANELS": (
        "plywood", "timber", "laminate", "veneer", "mdf", "particle board", "block board",
        "hdmr", "wpc board", "pvc board", "teak wood", "sal wood", "hardwood", "batten",
    ),
    "ROOFING_INSULATION": (
        "roofing", "roof sheet", "ceiling", "false ceiling", "insulation", "gypsum",
        "plaster of paris", "shingle", "polycarbonate sheet", "corrugated sheet", "thermocol",
        "xps", "rockwool", "acoustic panel", "asbestos sheet", "pop",
    ),
    "TOOLS_EQUIPMENT": (
        "power tool", "hand tool", "drill", "cutter", "angle grinder", "concrete mixer",
        "mixer machine", "needle vibrator", "scaffolding", "shuttering", "formwork",
        "safety helmet", "safety shoes", "harness", "safety gloves", "ladder", "trowel",
        "wheelbarrow", "plate compactor", "hoist", "construction machinery", "measuring tape",
    ),
    #: Construction-related but not one of the named families. These words say *that* something is
    #: construction, never *which* family, so they are excluded from the family match below --
    #: otherwise a breadcrumb reading "Building Material > Cement" files cement under "general",
    #: because "building material" is the longer phrase.
    "GENERAL_CONSTRUCTION": (
        "construction", "building material", "civil work", "site material", "hardware store",
    ),
}

#: The catch-all. Never wins a family match; only ever the fallback.
FALLBACK_CATEGORY = "GENERAL_CONSTRUCTION"

#: Words that mean "this is not a construction product", checked before any category match.
#: A general marketplace puts building material a few links from consumer goods, so a crawl that
#: cannot say no here returns a catalogue that is mostly not construction.
EXCLUDED_KEYWORDS: tuple[str, ...] = (
    "mobile phone", "smartphone", "laptop", "headphone", "earphone", "smartwatch", "television",
    "refrigerator", "washing machine", "air conditioner", "microwave",
    "t-shirt", "tshirt", "shirt", "saree", "kurta", "jeans", "footwear", "sandal", "handbag",
    "cosmetic", "shampoo", "perfume", "lipstick", "skin care", "grocery", "atta", "rice bag",
    "spices", "biscuit", "chocolate", "beverage", "pet food",
    "toy", "video game", "stationery", "textbook", "novel",
    "medicine", "tablet strip", "syrup", "surgical", "diagnostic",
    "car tyre", "bike accessory", "engine oil", "car seat cover",
    "gift card", "insurance", "recharge",
)

#: Subcategory hints. Purely a display convenience: the platform searches by category, and this
#: makes a 40,000-row catalogue browsable without inventing a second authoritative taxonomy.
SUBCATEGORY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "OPC cement": ("opc",),
    "PPC cement": ("ppc",),
    "White cement": ("white cement", "wall putty",),
    "Ready-mix concrete": ("ready mix", "readymix", "rmc",),
    "Clay bricks": ("clay brick", "red brick", "table moulded",),
    "AAC blocks": ("aac",),
    "Fly ash bricks": ("fly ash", "flyash",),
    "Paver blocks": ("paver",),
    "River sand": ("river sand",),
    "M-sand": ("m sand", "manufactured sand",),
    "Stone aggregate": ("aggregate", "grit", "kapchi",),
    "TMT bars": ("tmt", "rebar", "reinforcement bar",),
    "Structural sections": ("angle", "channel", "beam", "girder", "purlin",),
    "Steel pipes": ("ms pipe", "gi pipe", "square pipe",),
    "Vitrified tiles": ("vitrified",),
    "Ceramic tiles": ("ceramic tile",),
    "Marble and granite": ("marble", "granite",),
    "Interior paint": ("interior", "emulsion",),
    "Exterior paint": ("exterior", "weather",),
    "Waterproofing": ("waterproof",),
    "Adhesives": ("adhesive", "sealant", "epoxy",),
    "Wires and cables": ("wire", "cable",),
    "Switches and sockets": ("switch", "socket", "modular",),
    "Lighting": ("led", "light", "lamp", "luminaire",),
    "CPVC and UPVC pipes": ("cpvc", "upvc", "pvc pipe",),
    "Sanitaryware": ("water closet", "washbasin", "wash basin", "urinal", "cistern",),
    "Taps and fittings": ("faucet", "tap", "bib cock", "shower", "valve",),
    "Water tanks": ("water tank",),
    "Doors": ("door",),
    "Windows": ("window",),
    "Glass": ("glass", "glazing",),
    "Hardware and fittings": ("hinge", "lock", "handle", "hardware",),
    "Plywood": ("plywood", "ply ",),
    "Laminates": ("laminate", "veneer",),
    "Boards": ("mdf", "particle board", "block board", "wpc",),
    "Roofing sheets": ("roof sheet", "roofing", "corrugated", "polycarbonate",),
    "False ceiling": ("false ceiling", "ceiling",),
    "Insulation": ("insulation", "rockwool", "xps", "thermocol",),
    "Gypsum and POP": ("gypsum", "plaster of paris", "pop",),
    "Power tools": ("drill", "grinder", "cutter", "power tool",),
    "Safety equipment": ("helmet", "safety", "harness", "gloves",),
    "Site machinery": ("mixer", "vibrator", "compactor", "hoist", "machinery",),
    "Scaffolding and formwork": ("scaffold", "shuttering", "formwork",),
}

_WORD = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True)
class Classification:
    """What the taxonomy decided about a piece of text, and on what evidence."""

    category: str
    subcategory: str | None
    #: The keyword that decided it. Kept so a wrong classification can be traced to a rule rather
    #: than to "the classifier".
    matched: str | None
    construction: bool


def _normalise(text: str | None) -> str:
    if not text:
        return ""
    return " ".join(_WORD.findall(text.lower()))


def is_excluded(*texts: str | None) -> str | None:
    """The excluded keyword that rules this text out, or ``None``.

    Returns the word rather than a boolean so a crawl can log *why* it declined to follow a
    category, which is the difference between a tunable filter and an opaque one.
    """
    for text in texts:
        haystack = _normalise(text)
        if not haystack:
            continue
        for word in EXCLUDED_KEYWORDS:
            if _normalise(word) in haystack:
                return word
    return None


def classify(*texts: str | None) -> Classification:
    """Files a product under the construction taxonomy.

    Texts are weighed in the order given, so callers pass the site's own category path before the
    product name: a breadcrumb reading "Tools & Machinery" is a stronger signal than the word
    "cement" appearing in "Cement Mixer Machine". Within one text the longest keyword wins, which
    is what keeps "wash basin" out of the tiles aisle.

    A product that matches nothing is *not* discarded. The crawl already decided the page was worth
    reading; filing it as ``GENERAL_CONSTRUCTION`` keeps it findable, whereas a blank category is a
    row no search will ever return.
    """
    excluded = is_excluded(*texts)
    if excluded is not None:
        return Classification(FALLBACK_CATEGORY, None, excluded, construction=False)

    for text in texts:
        haystack = _normalise(text)
        if not haystack:
            continue
        best_code: str | None = None
        best_word: str | None = None
        for code, keywords in CATEGORY_KEYWORDS.items():
            if code == FALLBACK_CATEGORY:
                continue
            for keyword in keywords:
                normalised = _normalise(keyword)
                if normalised and normalised in haystack:
                    if best_word is None or len(normalised) > len(best_word):
                        best_code, best_word = code, normalised
        if best_code is not None:
            return Classification(best_code, _subcategory(texts), best_word, construction=True)

    return Classification(FALLBACK_CATEGORY, _subcategory(texts), None, construction=True)


def _subcategory(texts: tuple[str | None, ...]) -> str | None:
    """The most specific subcategory label the text supports, or nothing."""
    best_label: str | None = None
    best_length = 0
    for text in texts:
        haystack = _normalise(text)
        if not haystack:
            continue
        for label, keywords in SUBCATEGORY_KEYWORDS.items():
            for keyword in keywords:
                normalised = _normalise(keyword)
                if normalised and normalised in haystack and len(normalised) > best_length:
                    best_label, best_length = label, len(normalised)
        if best_label:
            return best_label
    return best_label


def is_construction_related(*texts: str | None) -> bool:
    """Whether a category or product is worth collecting at all.

    This is the filter between category discovery and crawling, so it is answered from the site's
    own wording before any page is fetched — declining to follow a link costs nothing, whereas
    crawling a consumer-electronics tree and discarding it afterwards costs the site's bandwidth.
    """
    return classify(*texts).construction


#: The codes the platform knows. A collector that sends anything else gets the server's own
#: classification instead, which is a graceful degradation rather than a failure.
KNOWN_CATEGORIES: frozenset[str] = frozenset(CATEGORY_KEYWORDS)
