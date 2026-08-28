"""Deterministic, versioned construction-material taxonomy and classifier."""

from __future__ import annotations

import html
import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from functools import cache
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field

TAXONOMY_VERSION = "construction-materials-1.0.0"


class ConstructionCategory(StrEnum):
    CEMENT_CONCRETE_MORTAR = "cement_concrete_mortar"
    BRICKS_BLOCKS_STONE = "bricks_blocks_stone"
    SAND_AGGREGATES_RAW_MATERIALS = "sand_aggregates_raw_materials"
    STEEL_METAL_PRODUCTS = "steel_metal_products"
    TILES_FLOORING_CLADDING = "tiles_flooring_cladding"
    PAINTS_ADHESIVES_CHEMICALS = "paints_adhesives_construction_chemicals"
    ELECTRICAL_LIGHTING = "electrical_wires_cables_switches_lighting"
    PLUMBING_SANITARYWARE = "plumbing_pipes_fittings_sanitaryware"
    DOORS_WINDOWS_GLASS_HARDWARE = "doors_windows_glass_aluminium_hardware"
    WOOD_BOARDS_LAMINATES = "wood_plywood_laminates_boards"
    ROOFING_INSULATION_GYPSUM = "roofing_insulation_ceiling_gypsum"
    TOOLS_MACHINERY_SAFETY = "tools_machinery_safety_accessories"
    OTHER_CONSTRUCTION = "other_construction"
    NOT_CONSTRUCTION = "not_construction"


Confidence = Annotated[Decimal, Field(ge=Decimal("0"), le=Decimal("1"))]


class ClassificationEvidence(BaseModel):
    """One explainable term match used by the deterministic classifier."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    field: str
    matched_term: str
    category: ConstructionCategory
    subcategory: str | None = None
    confidence: Confidence
    excerpt: str | None = None


class TaxonomyClassification(BaseModel):
    """Taxonomy decision stored with a normalized product for later reclassification."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    taxonomy_version: str = TAXONOMY_VERSION
    category: ConstructionCategory
    subcategory: str | None = None
    construction_related: bool
    confidence: Confidence
    evidence: list[ClassificationEvidence] = Field(default_factory=list)

    @property
    def matched_terms(self) -> tuple[str, ...]:
        return tuple(item.matched_term for item in self.evidence)


TaxonomyMatch = TaxonomyClassification


@dataclass(frozen=True)
class _Rule:
    category: ConstructionCategory
    subcategory: str
    terms: tuple[str, ...]
    strong: bool = True


def _rule(
    category: ConstructionCategory,
    subcategory: str,
    *terms: str,
    strong: bool = True,
) -> _Rule:
    return _Rule(category, subcategory, terms, strong)


# Ordering is part of the taxonomy contract and is used only as the final deterministic tie-break.
_RULES: tuple[_Rule, ...] = (
    _rule(
        ConstructionCategory.CEMENT_CONCRETE_MORTAR,
        "cement",
        "cement",
        "portland cement",
        "ordinary portland cement",
        "portland pozzolana cement",
        "opc 43",
        "opc 53",
        "ppc cement",
        "white cement",
    ),
    _rule(
        ConstructionCategory.CEMENT_CONCRETE_MORTAR,
        "concrete",
        "concrete",
        "ready mix concrete",
        "ready mixed concrete",
        "rmc concrete",
        "precast concrete",
        "concrete mix",
    ),
    _rule(
        ConstructionCategory.CEMENT_CONCRETE_MORTAR,
        "mortar_and_grout",
        "mortar",
        "masonry mortar",
        "dry mix mortar",
        "repair mortar",
        "cement grout",
        "floor screed",
    ),
    _rule(
        ConstructionCategory.BRICKS_BLOCKS_STONE,
        "bricks",
        "brick",
        "clay brick",
        "fly ash brick",
        "fire brick",
        "engineering brick",
    ),
    _rule(
        ConstructionCategory.BRICKS_BLOCKS_STONE,
        "blocks",
        "aac block",
        "autoclaved aerated concrete block",
        "concrete block",
        "hollow block",
        "solid block",
        "cinder block",
        "masonry block",
        "paver block",
    ),
    _rule(
        ConstructionCategory.BRICKS_BLOCKS_STONE,
        "building_stone",
        "building stone",
        "laterite stone",
        "limestone block",
        "sandstone block",
        "cobblestone",
        "masonry stone",
    ),
    _rule(
        ConstructionCategory.SAND_AGGREGATES_RAW_MATERIALS,
        "sand",
        "construction sand",
        "river sand",
        "manufactured sand",
        "m sand",
        "plastering sand",
        "silica sand",
    ),
    _rule(
        ConstructionCategory.SAND_AGGREGATES_RAW_MATERIALS,
        "aggregates_and_gravel",
        "construction aggregate",
        "coarse aggregate",
        "fine aggregate",
        "crushed stone",
        "stone aggregate",
        "gravel",
        "road base",
        "stone dust",
        "ballast",
    ),
    _rule(
        ConstructionCategory.STEEL_METAL_PRODUCTS,
        "reinforcement_steel",
        "tmt bar",
        "tmt steel",
        "reinforcement bar",
        "reinforcing bar",
        "steel rebar",
        "fe 500 tmt",
        "fe500 tmt",
        "fe 550 tmt",
        "fe550 tmt",
    ),
    _rule(
        ConstructionCategory.STEEL_METAL_PRODUCTS,
        "structural_steel",
        "structural steel",
        "steel beam",
        "i beam",
        "h beam",
        "steel channel",
        "steel angle",
        "steel joist",
        "steel plate",
        "metal decking",
    ),
    _rule(
        ConstructionCategory.STEEL_METAL_PRODUCTS,
        "metal_pipes_and_sheets",
        "steel pipe",
        "mild steel pipe",
        "ms pipe",
        "gi pipe",
        "galvanized pipe",
        "steel sheet",
        "metal sheet",
        "wire mesh",
        "welded mesh",
    ),
    _rule(
        ConstructionCategory.STEEL_METAL_PRODUCTS,
        "metal_products",
        "construction steel",
        "stainless steel railing",
        "metal fabrication",
        "aluminium profile",
        "aluminum profile",
        "metal profile",
        "steel",
        strong=False,
    ),
    _rule(
        ConstructionCategory.TILES_FLOORING_CLADDING,
        "tiles",
        "floor tile",
        "wall tile",
        "ceramic tile",
        "vitrified tile",
        "porcelain tile",
        "mosaic tile",
        "terrazzo tile",
        "tile",
    ),
    _rule(
        ConstructionCategory.TILES_FLOORING_CLADDING,
        "natural_stone_surfaces",
        "marble slab",
        "granite slab",
        "marble tile",
        "granite tile",
        "kota stone",
        "quartz slab",
        "natural stone slab",
        "countertop stone",
    ),
    _rule(
        ConstructionCategory.TILES_FLOORING_CLADDING,
        "flooring",
        "wood flooring",
        "vinyl flooring",
        "laminate flooring",
        "engineered flooring",
        "epoxy flooring",
        "floor covering",
    ),
    _rule(
        ConstructionCategory.TILES_FLOORING_CLADDING,
        "wall_cladding",
        "wall cladding",
        "facade cladding",
        "stone cladding",
        "cladding panel",
        "exterior cladding",
    ),
    _rule(
        ConstructionCategory.PAINTS_ADHESIVES_CHEMICALS,
        "paints_and_primers",
        "interior paint",
        "exterior paint",
        "wall paint",
        "cement paint",
        "emulsion paint",
        "enamel paint",
        "paint primer",
        "wall primer",
        "metal primer",
        "wood primer",
        "wall putty",
    ),
    _rule(
        ConstructionCategory.PAINTS_ADHESIVES_CHEMICALS,
        "waterproofing",
        "waterproofing",
        "waterproof membrane",
        "damp proofing",
        "roof sealant",
        "water repellent coating",
    ),
    _rule(
        ConstructionCategory.PAINTS_ADHESIVES_CHEMICALS,
        "adhesives_and_sealants",
        "tile adhesive",
        "construction adhesive",
        "epoxy adhesive",
        "joint sealant",
        "silicone sealant",
        "pu sealant",
        "flooring adhesive",
    ),
    _rule(
        ConstructionCategory.PAINTS_ADHESIVES_CHEMICALS,
        "construction_chemicals",
        "construction chemical",
        "concrete admixture",
        "waterproofing admixture",
        "bonding agent",
        "curing compound",
        "concrete plasticizer",
        "concrete hardener",
        "chemical anchor",
    ),
    _rule(
        ConstructionCategory.ELECTRICAL_LIGHTING,
        "wires_and_cables",
        "electrical wire",
        "electric wire",
        "electrical cable",
        "power cable",
        "house wire",
        "armoured cable",
        "flexible cable",
    ),
    _rule(
        ConstructionCategory.ELECTRICAL_LIGHTING,
        "switches_and_distribution",
        "electrical switch",
        "modular switch",
        "electrical socket",
        "power socket",
        "distribution board",
        "circuit breaker",
        "electrical panel",
        "mcb switch",
        "rccb",
    ),
    _rule(
        ConstructionCategory.ELECTRICAL_LIGHTING,
        "conduit_and_accessories",
        "electrical conduit",
        "conduit pipe",
        "cable tray",
        "junction box",
        "electrical fitting",
    ),
    _rule(
        ConstructionCategory.ELECTRICAL_LIGHTING,
        "lighting",
        "construction floodlight",
        "site floodlight",
        "led panel light",
        "ceiling light",
        "wall light",
        "outdoor light fixture",
        "luminaire",
        "lighting fixture",
    ),
    _rule(
        ConstructionCategory.PLUMBING_SANITARYWARE,
        "pipes_and_fittings",
        "plumbing pipe",
        "water pipe",
        "pvc pipe",
        "upvc pipe",
        "cpvc pipe",
        "hdpe pipe",
        "ppr pipe",
        "pipe fitting",
        "cpvc elbow",
        "pvc elbow",
        "pipe coupling",
        "drainage pipe",
        "sewer pipe",
    ),
    _rule(
        ConstructionCategory.PLUMBING_SANITARYWARE,
        "valves_and_pumps",
        "plumbing valve",
        "gate valve",
        "ball valve",
        "check valve",
        "water pump",
        "sump pump",
        "pressure pump",
    ),
    _rule(
        ConstructionCategory.PLUMBING_SANITARYWARE,
        "tanks",
        "water tank",
        "overhead tank",
        "underground tank",
        "septic tank",
    ),
    _rule(
        ConstructionCategory.PLUMBING_SANITARYWARE,
        "sanitaryware_and_faucets",
        "sanitaryware",
        "sanitary ware",
        "wash basin",
        "water closet",
        "toilet seat",
        "toilet pan",
        "urinal",
        "bathroom faucet",
        "kitchen faucet",
        "water tap",
        "shower mixer",
        "bottle trap",
    ),
    _rule(
        ConstructionCategory.DOORS_WINDOWS_GLASS_HARDWARE,
        "doors_and_frames",
        "building door",
        "wooden door",
        "flush door",
        "fire rated door",
        "door frame",
        "sliding door",
        "security door",
    ),
    _rule(
        ConstructionCategory.DOORS_WINDOWS_GLASS_HARDWARE,
        "windows",
        "building window",
        "aluminium window",
        "aluminum window",
        "upvc window",
        "window frame",
        "sliding window",
        "casement window",
    ),
    _rule(
        ConstructionCategory.DOORS_WINDOWS_GLASS_HARDWARE,
        "architectural_glass",
        "architectural glass",
        "toughened glass",
        "tempered glass",
        "laminated glass",
        "window glass",
        "glass partition",
        "insulated glass unit",
        "glass",
        strong=False,
    ),
    _rule(
        ConstructionCategory.DOORS_WINDOWS_GLASS_HARDWARE,
        "architectural_hardware",
        "door hardware",
        "window hardware",
        "door lock",
        "door handle",
        "door hinge",
        "tower bolt",
        "door closer",
        "cabinet hardware",
        "architectural hardware",
        "fastener",
        "anchor bolt",
    ),
    _rule(
        ConstructionCategory.WOOD_BOARDS_LAMINATES,
        "timber_and_wood",
        "construction timber",
        "structural timber",
        "sawn timber",
        "lumber board",
        "hardwood plank",
        "softwood plank",
        "wood",
        strong=False,
    ),
    _rule(
        ConstructionCategory.WOOD_BOARDS_LAMINATES,
        "plywood_and_veneers",
        "plywood",
        "marine plywood",
        "commercial plywood",
        "shuttering plywood",
        "wood veneer",
        "decorative veneer",
    ),
    _rule(
        ConstructionCategory.WOOD_BOARDS_LAMINATES,
        "laminates_and_boards",
        "decorative laminate",
        "high pressure laminate",
        "particle board",
        "mdf board",
        "hdf board",
        "osb board",
        "oriented strand board",
        "block board",
        "wood board",
    ),
    _rule(
        ConstructionCategory.ROOFING_INSULATION_GYPSUM,
        "roofing",
        "roofing sheet",
        "roof sheet",
        "roof tile",
        "roof shingle",
        "metal roofing",
        "polycarbonate roofing",
        "roofing membrane",
        "rain gutter",
    ),
    _rule(
        ConstructionCategory.ROOFING_INSULATION_GYPSUM,
        "insulation",
        "building insulation",
        "thermal insulation",
        "acoustic insulation",
        "glass wool",
        "rock wool",
        "mineral wool",
        "insulation board",
        "xps board",
        "eps board",
    ),
    _rule(
        ConstructionCategory.ROOFING_INSULATION_GYPSUM,
        "ceilings_and_gypsum",
        "false ceiling",
        "ceiling panel",
        "ceiling tile",
        "gypsum board",
        "gypsum plaster",
        "plasterboard",
        "drywall board",
        "drywall sheet",
        "fibre cement board",
        "fiber cement board",
        "calcium silicate board",
        "plaster of paris",
    ),
    _rule(
        ConstructionCategory.TOOLS_MACHINERY_SAFETY,
        "hand_and_power_tools",
        "construction tool",
        "masonry tool",
        "power drill",
        "hammer drill",
        "angle grinder",
        "tile cutter",
        "concrete cutter",
        "circular saw",
        "demolition hammer",
    ),
    _rule(
        ConstructionCategory.TOOLS_MACHINERY_SAFETY,
        "construction_machinery",
        "construction machinery",
        "concrete mixer",
        "concrete vibrator",
        "bar bending machine",
        "plate compactor",
        "earth compactor",
        "power trowel",
        "block making machine",
        "material hoist",
    ),
    _rule(
        ConstructionCategory.TOOLS_MACHINERY_SAFETY,
        "safety_equipment",
        "construction safety",
        "safety helmet",
        "hard hat",
        "safety harness",
        "safety shoe",
        "work glove",
        "reflective vest",
        "personal protective equipment",
        "ppe kit",
    ),
    _rule(
        ConstructionCategory.TOOLS_MACHINERY_SAFETY,
        "site_accessories",
        "construction accessory",
        "scaffolding",
        "formwork",
        "shuttering plate",
        "construction ladder",
        "wheelbarrow",
        "builder hardware",
    ),
    _rule(
        ConstructionCategory.OTHER_CONSTRUCTION,
        "general_construction_material",
        "construction material",
        "building material",
        "building product",
        "civil construction product",
        "home building supply",
    ),
)


CONSTRUCTION_TAXONOMY: dict[ConstructionCategory, tuple[str, ...]] = {
    category: tuple(dict.fromkeys(rule.subcategory for rule in _RULES if rule.category == category))
    for category in ConstructionCategory
    if category is not ConstructionCategory.NOT_CONSTRUCTION
}


_FIELD_CONFIDENCE: dict[str, Decimal] = {
    "product_category": Decimal("0.98"),
    "category": Decimal("0.98"),
    "subcategory": Decimal("0.97"),
    "source_category_path": Decimal("0.95"),
    "product_name": Decimal("0.88"),
    "name": Decimal("0.88"),
    "text": Decimal("0.82"),
    "material": Decimal("0.78"),
    "product_description": Decimal("0.62"),
    "description": Decimal("0.62"),
    "specifications": Decimal("0.58"),
    "technical_specifications": Decimal("0.58"),
    "additional_attributes": Decimal("0.52"),
}

_CLASSIFIED_FIELDS = tuple(_FIELD_CONFIDENCE)
_EXPLICIT_CONTEXT_FIELDS = {"product_category", "category", "subcategory", "source_category_path"}
_NEGATIVE_CONTEXT = (
    "board game",
    "cement grey shirt",
    "cement gray shirt",
    "brick phone case",
    "hardware wallet",
    "pipe tobacco",
    "steel bottle",
    "steel lunch box",
    "tile tracker",
    "beach sandals",
    "cosmetic",
    "toy brick",
)


def _normalize_search_text(value: str) -> str:
    value = html.unescape(value)
    value = unicodedata.normalize("NFKC", value).casefold()
    value = re.sub(r"[^\w]+", " ", value, flags=re.UNICODE)
    return re.sub(r"\s+", " ", value).strip()


def _flatten_text(value: Any) -> Iterable[str]:
    if value is None:
        return
    if isinstance(value, Mapping):
        for key in sorted(value, key=lambda item: str(item).casefold()):
            yield str(key)
            yield from _flatten_text(value[key])
    elif isinstance(value, (list, tuple, set, frozenset)):
        items = value if not isinstance(value, (set, frozenset)) else sorted(value, key=str)
        for item in items:
            yield from _flatten_text(item)
    elif isinstance(value, (str, int, float, Decimal)):
        yield str(value)


@cache
def _term_pattern(term: str) -> re.Pattern[str]:
    normalized = _normalize_search_text(term)
    parts = [re.escape(part) for part in normalized.split()]
    # Hyphens, punctuation and whitespace are equivalent after search-text normalization.
    plural = "" if normalized.endswith(("s", "y")) else r"(?:s|es)?"
    phrase = r"\s+".join(parts) + plural
    return re.compile(rf"(?<!\w){phrase}(?!\w)", flags=re.UNICODE)


def _input_fields(
    product: Mapping[str, Any] | BaseModel | str | None,
    supplied: Mapping[str, Any],
) -> dict[str, Any]:
    if product is None:
        values: dict[str, Any] = {}
    elif isinstance(product, str):
        values = {"text": product}
    elif isinstance(product, BaseModel):
        values = product.model_dump(mode="python")
    elif isinstance(product, Mapping):
        values = dict(product)
    else:
        raise TypeError("product must be a mapping, Pydantic model, string, or None")
    values.update(supplied)
    return values


def classify_construction_product(
    product: Mapping[str, Any] | BaseModel | str | None = None,
    **fields: Any,
) -> TaxonomyClassification:
    """Classify a raw record or free-text haystack with reproducible, stored evidence.

    The function is intentionally independent of Scrapy.  A spider can call it on a link label or
    breadcrumb string, while the normalizer can pass a complete ``RawProduct``.
    """

    values = _input_fields(product, fields)
    searchable: dict[str, str] = {}
    for field in _CLASSIFIED_FIELDS:
        if field not in values:
            continue
        joined = " ".join(_flatten_text(values[field]))
        if normalized := _normalize_search_text(joined):
            searchable[field] = normalized

    scored: dict[ConstructionCategory, Decimal] = defaultdict(Decimal)
    evidence_by_category: dict[ConstructionCategory, list[ClassificationEvidence]] = defaultdict(list)
    strong_matches: dict[ConstructionCategory, list[tuple[str, str]]] = defaultdict(list)
    seen: set[tuple[str, ConstructionCategory, str, str]] = set()

    for field, text in searchable.items():
        field_confidence = _FIELD_CONFIDENCE[field]
        for rule in _RULES:
            for term in rule.terms:
                if not _term_pattern(term).search(text):
                    continue
                normalized_term = _normalize_search_text(term)
                marker = (field, rule.category, rule.subcategory, normalized_term)
                if marker in seen:
                    continue
                seen.add(marker)
                word_count = len(normalized_term.split())
                specificity = Decimal("1") + min(Decimal("0.24"), Decimal(word_count - 1) * Decimal("0.08"))
                scored[rule.category] += field_confidence * specificity
                if rule.strong:
                    strong_matches[rule.category].append((field, normalized_term))
                match = _term_pattern(term).search(text)
                assert match is not None
                start = max(0, match.start() - 45)
                end = min(len(text), match.end() + 45)
                evidence_by_category[rule.category].append(
                    ClassificationEvidence(
                        field=field,
                        matched_term=normalized_term,
                        category=rule.category,
                        subcategory=rule.subcategory,
                        confidence=field_confidence,
                        excerpt=text[start:end],
                    )
                )

    if not scored:
        if values.get("construction_context") is True:
            evidence = ClassificationEvidence(
                field="construction_context",
                matched_term="adapter confirmed construction category",
                category=ConstructionCategory.OTHER_CONSTRUCTION,
                subcategory="general_construction_material",
                confidence=Decimal("0.55"),
            )
            return TaxonomyClassification(
                category=ConstructionCategory.OTHER_CONSTRUCTION,
                subcategory="general_construction_material",
                construction_related=True,
                confidence=Decimal("0.55"),
                evidence=[evidence],
            )
        return TaxonomyClassification(
            category=ConstructionCategory.NOT_CONSTRUCTION,
            construction_related=False,
            confidence=Decimal("0"),
        )

    category_order = {category: index for index, category in enumerate(ConstructionCategory)}
    winner = max(
        scored,
        key=lambda category: (
            scored[category],
            max(item.confidence for item in evidence_by_category[category]),
            -category_order[category],
        ),
    )
    winner_evidence = sorted(
        evidence_by_category[winner],
        key=lambda item: (-item.confidence, item.field, item.subcategory or "", item.matched_term),
    )

    whole_haystack = " ".join(searchable.values())
    has_negative_context = any(marker in whole_haystack for marker in _NEGATIVE_CONTEXT)
    has_explicit_context = any(item.field in _EXPLICIT_CONTEXT_FIELDS for item in winner_evidence)
    has_specific_strong_match = any(
        len(term.split()) > 1 for _field, term in strong_matches.get(winner, ())
    )
    if has_negative_context and not has_explicit_context and not has_specific_strong_match:
        return TaxonomyClassification(
            category=ConstructionCategory.NOT_CONSTRUCTION,
            construction_related=False,
            confidence=Decimal("0.90"),
        )

    # Choose the subcategory with the same weighted rules used for the top-level decision.
    subcategory_scores: dict[str, Decimal] = defaultdict(Decimal)
    for item in winner_evidence:
        if item.subcategory:
            words = len(item.matched_term.split())
            specificity = Decimal("1") + min(Decimal("0.24"), Decimal(words - 1) * Decimal("0.08"))
            subcategory_scores[item.subcategory] += item.confidence * specificity
    subcategory = max(
        subcategory_scores,
        key=lambda value: (subcategory_scores[value], value),
    )

    strongest = max(item.confidence for item in winner_evidence)
    corroborating_fields = len({item.field for item in winner_evidence}) - 1
    corroborating_terms = len({item.matched_term for item in winner_evidence}) - 1
    confidence = min(
        Decimal("0.99"),
        strongest
        + Decimal(max(0, corroborating_fields)) * Decimal("0.025")
        + Decimal(max(0, min(2, corroborating_terms))) * Decimal("0.01"),
    )
    return TaxonomyClassification(
        category=winner,
        subcategory=subcategory,
        construction_related=True,
        confidence=confidence,
        evidence=winner_evidence,
    )


def is_construction_product(
    product: Mapping[str, Any] | BaseModel | str | None = None,
    **fields: Any,
) -> bool:
    """Fast call-site spelling for the classifier's boolean decision."""

    return classify_construction_product(product, **fields).construction_related


classify_product = classify_construction_product


__all__ = [
    "CONSTRUCTION_TAXONOMY",
    "TAXONOMY_VERSION",
    "ClassificationEvidence",
    "ConstructionCategory",
    "TaxonomyClassification",
    "TaxonomyMatch",
    "classify_construction_product",
    "classify_product",
    "is_construction_product",
]
