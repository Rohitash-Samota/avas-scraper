"""The materials AVAS prices, and where a market rate for each one can be read.

Collecting bricks alone left every other line of a customer's estimate falling back to the
administrator's per-square-foot allowance: seventeen lines quoted at 70% confidence from one blended
rate, with no market evidence behind any of them. This catalogue is the list of things a takeoff
actually asks for, so a run can bring back a rate for each of them.

Two fields carry the weight and are worth reading carefully:

``category`` and ``unit`` are the takeoff's own vocabulary, not the supplier's. AVAS only prices a
line from evidence whose item type, category, unit and quality tier all match the requirement, so a
row collected as ``BRICK`` per ``1000_NOS`` is approved, visible and never used. Every entry here is
written in the terms the quantity takeoff will ask in, and :data:`Material.unit_factor` records what
had to be divided out to get there.

``floor`` and ``ceiling`` are per-material plausibility bands. A single global range cannot tell a
₹5 cement bag from a ₹5 brick, so each material carries the range a reviewer would recognise for it
and anything outside is dropped before it reaches the queue rather than wasting their attention.

Nothing here approves anything. Every row still enters as a PENDING submission on the SCRAPER
channel — Tier 3 market observation — and an administrator decides whether it prices anything.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal


@dataclass(frozen=True)
class Material:
    """One thing AVAS buys, and the terms a collected rate for it has to be expressed in."""

    #: Stable key used to select materials from configuration.
    code: str
    #: Human label used in logs and in the observation's item name when the listing has none.
    label: str
    #: The takeoff category this evidence must match to be priced from.
    category: str
    #: The takeoff unit this evidence must match to be priced from.
    unit: str
    #: MATERIAL, LABOUR, PACKAGE or SERVICE, matching the takeoff line's item type.
    item_type: str = "MATERIAL"
    #: IndiaMART directory path segment, e.g. "bricks" in dir.indiamart.com/<city>/bricks.html.
    directory: str | None = None
    #: What a listing for this material is usually priced per, before normalisation.
    listed_unit: str = "NOS"
    #: Divisor taking the listed rate to :data:`unit`. 1000 turns a per-1000 rate into a per-piece one.
    unit_factor: Decimal = Decimal(1)
    #: Plausibility band for the *normalised* rate, in rupees.
    floor: Decimal = Decimal("1")
    ceiling: Decimal = Decimal("1000000")
    #: Search phrasing for the keyed Google source, with ``{city}`` substituted per run.
    query: str = ""
    #: Extra words that make a listing worth reading, used to bias the search only.
    keywords: tuple[str, ...] = field(default_factory=tuple)

    def search_query(self, city: str) -> str:
        template = self.query or f"{self.label} price {{city}}"
        return template.format(city=city)

    def directory_url(self, city: str) -> str | None:
        if not self.directory:
            return None
        slug = city.strip().lower().replace(" ", "-")
        return f"https://dir.indiamart.com/{slug}/{self.directory}.html"


#: Priced in the takeoff's own terms. Bands are indicative Indian market ranges, wide on purpose:
#: they exist to reject nonsense, not to second-guess a reviewer on what a fair rate is.
CATALOGUE: tuple[Material, ...] = (
    Material(
        code="MASONRY_BRICK",
        label="Red clay bricks",
        category="MASONRY",
        unit="EACH",
        directory="bricks",
        listed_unit="1000_NOS",
        unit_factor=Decimal(1000),
        floor=Decimal("3"),
        ceiling=Decimal("40"),
        query="red clay bricks price per 1000 {city}",
        keywords=("first class", "table moulded"),
    ),
    Material(
        code="MASONRY_AAC",
        label="AAC blocks",
        category="MASONRY",
        unit="EACH",
        directory="aac-blocks",
        listed_unit="NOS",
        floor=Decimal("20"),
        ceiling=Decimal("400"),
        query="AAC block price per piece {city}",
    ),
    Material(
        code="CEMENT",
        label="OPC 53 grade cement",
        category="CEMENT",
        unit="BAG",
        directory="cement",
        listed_unit="BAG",
        floor=Decimal("200"),
        ceiling=Decimal("800"),
        query="cement price per bag 50 kg {city}",
        keywords=("OPC 53", "PPC"),
    ),
    Material(
        code="STEEL",
        label="TMT reinforcement bars",
        category="STEEL",
        unit="KG",
        directory="tmt-bars",
        listed_unit="KG",
        floor=Decimal("30"),
        ceiling=Decimal("120"),
        query="TMT bar price per kg {city}",
        keywords=("Fe500", "Fe550D"),
    ),
    Material(
        code="AGGREGATE_SAND",
        label="River and manufactured sand",
        category="AGGREGATE",
        unit="CU_FT",
        directory="river-sand",
        listed_unit="CFT",
        floor=Decimal("15"),
        ceiling=Decimal("150"),
        query="river sand price per cft {city}",
    ),
    Material(
        code="AGGREGATE_STONE",
        label="Stone aggregate",
        category="AGGREGATE",
        unit="CU_FT",
        directory="stone-aggregate",
        listed_unit="CFT",
        floor=Decimal("15"),
        ceiling=Decimal("150"),
        query="20mm stone aggregate price per cft {city}",
    ),
    Material(
        code="FLOORING_TILE",
        label="Vitrified floor tiles",
        category="FLOORING",
        unit="SQ_FT",
        directory="vitrified-tiles",
        listed_unit="SQFT",
        floor=Decimal("25"),
        ceiling=Decimal("500"),
        query="vitrified floor tiles price per square feet {city}",
    ),
    Material(
        code="PAINT",
        label="Interior emulsion paint",
        category="PAINT",
        unit="LITRE",
        directory="wall-paint",
        listed_unit="LITRE",
        floor=Decimal("80"),
        ceiling=Decimal("1200"),
        query="interior emulsion paint price per litre {city}",
    ),
    Material(
        code="DOORS_WINDOWS",
        label="Doors and windows",
        category="DOORS_WINDOWS",
        unit="EACH",
        item_type="PACKAGE",
        directory="wooden-door",
        listed_unit="NOS",
        floor=Decimal("1500"),
        ceiling=Decimal("120000"),
        query="flush door with frame price {city}",
    ),
    Material(
        code="KITCHEN_BATHROOM",
        label="Sanitaryware and kitchen fittings",
        category="KITCHEN_BATHROOM",
        unit="PACKAGE",
        item_type="PACKAGE",
        directory="sanitary-ware",
        listed_unit="NOS",
        floor=Decimal("2000"),
        ceiling=Decimal("500000"),
        query="bathroom sanitaryware set price {city}",
    ),
    Material(
        code="ELECTRICAL",
        label="Electrical wiring and points",
        category="ELECTRICAL",
        unit="POINT",
        item_type="PACKAGE",
        directory="electrical-wire",
        listed_unit="NOS",
        floor=Decimal("300"),
        ceiling=Decimal("12000"),
        query="electrical wiring point rate per point {city}",
    ),
    Material(
        code="PLUMBING",
        label="Plumbing points and CPVC piping",
        category="PLUMBING",
        unit="POINT",
        item_type="PACKAGE",
        directory="cpvc-pipes",
        listed_unit="NOS",
        floor=Decimal("500"),
        ceiling=Decimal("25000"),
        query="plumbing point rate per point {city}",
    ),
    Material(
        code="WATERPROOFING",
        label="Waterproofing compound and membrane",
        category="WATERPROOFING",
        unit="SQ_FT",
        item_type="PACKAGE",
        directory="waterproofing-chemicals",
        listed_unit="SQFT",
        floor=Decimal("15"),
        ceiling=Decimal("900"),
        query="terrace waterproofing rate per square feet {city}",
    ),
    Material(
        code="CIVIL_LABOUR",
        label="Civil construction labour",
        category="CIVIL_LABOUR",
        unit="SQ_FT",
        item_type="LABOUR",
        listed_unit="SQFT",
        floor=Decimal("40"),
        ceiling=Decimal("600"),
        query="house construction labour rate per square feet {city}",
    ),
    Material(
        code="FINISH_LABOUR",
        label="Flooring and finishing labour",
        category="FINISH_LABOUR",
        unit="SQ_FT",
        item_type="LABOUR",
        listed_unit="SQFT",
        floor=Decimal("15"),
        ceiling=Decimal("300"),
        query="tile laying labour rate per square feet {city}",
    ),
)

BY_CODE: dict[str, Material] = {material.code: material for material in CATALOGUE}


def select(codes: list[str] | tuple[str, ...] | None) -> list[Material]:
    """The materials named, or the whole catalogue when nothing is named.

    Unknown codes are an operator typo, not a runtime condition to absorb: a run that silently
    collected nothing because ``CEMNT`` was misspelt would look exactly like a run whose source was
    blocked.
    """
    if not codes:
        return list(CATALOGUE)
    chosen: list[Material] = []
    unknown: list[str] = []
    for code in codes:
        key = code.strip().upper()
        if not key:
            continue
        material = BY_CODE.get(key)
        if material is None:
            unknown.append(key)
        else:
            chosen.append(material)
    if unknown:
        raise ValueError(
            f"Unknown material code(s): {', '.join(unknown)}. "
            f"Known codes: {', '.join(sorted(BY_CODE))}")
    return chosen
