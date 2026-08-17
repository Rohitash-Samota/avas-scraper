"""Normalised shape of a collected price observation.

Everything a collector produces is an *observation*, never a price. It enters AVAS as a PENDING
submission on the SCRAPER channel and cannot influence a customer estimate until an administrator
approves it, matching the Tier 3 "market observation" rule in the AVAS specification.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation

from pydantic import BaseModel, Field, field_validator

#: Units AVAS prices against, keyed by the phrasings suppliers actually publish.
UNIT_ALIASES: dict[str, str] = {
    "1000": "1000_NOS",
    "1000 nos": "1000_NOS",
    "1000 pieces": "1000_NOS",
    "1000 piece": "1000_NOS",
    "per 1000": "1000_NOS",
    "thousand": "1000_NOS",
    "piece": "NOS",
    "pieces": "NOS",
    "nos": "NOS",
    "no": "NOS",
    "bag": "BAG",
    "bags": "BAG",
    "kg": "KG",
    "quintal": "QUINTAL",
    "ton": "TONNE",
    "tonne": "TONNE",
    "mt": "TONNE",
    "cubic feet": "CFT",
    "cft": "CFT",
    "cubic meter": "CUM",
    "cum": "CUM",
    "square feet": "SQFT",
    "sq ft": "SQFT",
    "sqft": "SQFT",
    "square meter": "SQM",
    "litre": "LITRE",
    "liter": "LITRE",
}

_PRICE = re.compile(r"(?:₹|rs\.?|inr)\s*([\d,]+(?:\.\d{1,2})?)", re.IGNORECASE)
_BARE_NUMBER = re.compile(r"([\d,]+(?:\.\d{1,2})?)")


class PriceObservation(BaseModel):
    """One supplier listing, normalised into the AVAS submission contract."""

    item_name: str = Field(max_length=160)
    category: str = Field(max_length=40)
    city: str = Field(max_length=100)
    unit: str = Field(max_length=40)
    unit_price: Decimal
    observed_on: date
    supplier_name: str | None = Field(default=None, max_length=160)
    brand_name: str | None = Field(default=None, max_length=120)
    specification: str | None = Field(default=None, max_length=1000)
    source: str = Field(max_length=160)
    source_url: str = Field(max_length=1000)
    quality_tier: str = "STANDARD"
    item_type: str = "MATERIAL"

    @field_validator("unit_price")
    @classmethod
    def _positive(cls, value: Decimal) -> Decimal:
        if value <= 0:
            raise ValueError("A price observation must be positive")
        return value

    def to_submission(self, collector_run_id: str) -> dict:
        """Renders the AVAS `POST /api/v1/pricing/submissions` body."""
        return {
            "itemName": self.item_name,
            "itemType": self.item_type,
            "category": self.category,
            "qualityTier": self.quality_tier,
            "city": self.city,
            "unit": self.unit,
            "unitPrice": str(self.unit_price),
            "observedOn": self.observed_on.isoformat(),
            "supplierName": self.supplier_name,
            "brandName": self.brand_name,
            "specification": self.specification,
            "source": self.source,
            "sourceChannel": "SCRAPER",
            "sourceUrl": self.source_url,
            "collectorRunId": collector_run_id,
            # A listing is a headline rate: what it includes is unknown until a human checks.
            "materialIncluded": True,
            "labourIncluded": False,
            "transportIncluded": False,
        }


def parse_price(text: str | None) -> Decimal | None:
    """Extracts a rupee amount from listing text such as ``₹ 7,200 / 1000 Pieces``."""
    if not text:
        return None
    match = _PRICE.search(text) or _BARE_NUMBER.search(text)
    if not match:
        return None
    try:
        value = Decimal(match.group(1).replace(",", ""))
    except InvalidOperation:
        return None
    return value if value > 0 else None


def parse_unit(text: str | None, default: str = "NOS") -> str:
    """Maps a supplier's unit phrasing onto the AVAS unit vocabulary."""
    if not text:
        return default
    lowered = text.lower()
    if "/" in lowered:
        lowered = lowered.split("/", 1)[1]
    lowered = lowered.strip(" .")
    # Longest alias first so "1000 pieces" is not matched as "pieces".
    for alias in sorted(UNIT_ALIASES, key=len, reverse=True):
        if alias in lowered:
            return UNIT_ALIASES[alias]
    return default


#: How many of the takeoff's unit one listed unit contains. Only true multiples belong here: a
#: per-1000 rate really is a thousand per-piece rates, whereas cubic feet and cubic metres are a
#: different measurement and must never be folded together.
UNIT_MULTIPLES: dict[tuple[str, str], Decimal] = {
    ("1000_NOS", "EACH"): Decimal(1000),
    ("1000_NOS", "NOS"): Decimal(1000),
    ("QUINTAL", "KG"): Decimal(100),
    ("TONNE", "KG"): Decimal(1000),
}


def normalise_rate(price: Decimal, listed_unit: str, target_unit: str) -> Decimal | None:
    """Restates a listed rate in the unit the quantity takeoff measures in.

    A brick advertised at ``₹7,200 / 1000 Pieces`` and a takeoff line asking for ``MASONRY`` per
    ``EACH`` describe the same rate; AVAS matches evidence on the literal unit, so without this the
    row is approved and then never priced from. Dividing here — where the listing's own wording is
    still in hand — is the only place the factor is knowable, and the original text travels with the
    observation so a reviewer can see what was done to it.

    Returns ``None`` when the two units are not multiples of one another, because a rate that cannot
    be restated honestly must not be restated at all.
    """
    listed = (listed_unit or "").strip().upper()
    target = (target_unit or "").strip().upper()
    if not target or listed == target:
        return price
    divisor = UNIT_MULTIPLES.get((listed, target))
    if divisor is None:
        # Equivalent spellings of one unit, which need no arithmetic.
        if EQUIVALENT_UNITS.get(listed) == EQUIVALENT_UNITS.get(target) and listed and target:
            return price
        return None
    return (price / divisor).quantize(Decimal("0.0001"))


#: Different spellings of one unit. Purely orthographic, mirroring the platform's own synonyms.
EQUIVALENT_UNITS: dict[str, str] = {
    "NOS": "EACH", "NO": "EACH", "EACH": "EACH", "PIECE": "EACH", "PIECES": "EACH", "PCS": "EACH",
    "CFT": "CU_FT", "CU_FT": "CU_FT", "CUBIC_FEET": "CU_FT",
    "SQFT": "SQ_FT", "SQ_FT": "SQ_FT", "SQUARE_FEET": "SQ_FT",
    "BAG": "BAG", "BAGS": "BAG",
    "KG": "KG", "LITRE": "LITRE", "LITER": "LITRE",
    "POINT": "POINT", "PACKAGE": "PACKAGE",
}
