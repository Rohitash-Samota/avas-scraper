"""Run orchestration: collect, sanity-filter, de-duplicate, submit."""

from __future__ import annotations

import logging
from collections import Counter
from datetime import UTC, date, datetime
from decimal import Decimal

from .catalogue import Material, select
from .client import AvasClient, SubmissionResult
from .config import Settings
from .fetcher import Fetcher, RobotsDisallowed
from .models import PriceObservation
from .sources.google_cse import GoogleSearchSource
from .sources.indiamart import IndiaMartSource

log = logging.getLogger(__name__)


def build_run_id(prefix: str = "collect") -> str:
    return f"{prefix}-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}"


def default_sources(settings: Settings) -> list:
    """One source per material per city, so every line of a takeoff has somewhere to get a rate.

    Collecting bricks alone left seventeen of the eighteen lines in a customer's estimate priced from
    the administrator's blended per-square-foot allowance. The catalogue is walked in full here, and
    a material with no directory of its own falls to the keyed search rather than being skipped.
    """
    materials = select(settings.materials)
    cities = [city.strip() for city in settings.cities if city and city.strip()] or ["Jaipur"]
    google = settings.google_enabled()
    if not google:
        log.info("Google source disabled: set AVAS_SCRAPER_GOOGLE_API_KEY and "
                 "AVAS_SCRAPER_GOOGLE_CSE_ID to enable it")

    sources: list = []
    for city in cities:
        for material in materials:
            url = material.directory_url(city)
            if url:
                sources.append(IndiaMartSource(url, city=city, material=material))
            if google:
                sources.append(GoogleSearchSource(
                    api_key=settings.google_api_key,
                    cse_id=settings.google_cse_id,
                    query=material.search_query(city),
                    city=city,
                    category=material.category,
                    material=material,
                ))
            elif not url:
                log.info("no source for %s in %s: it has no directory and the keyed search is off",
                         material.code, city)
    log.info("collecting %s material(s) across %s city/cities from %s source(s)",
             len(materials), len(cities), len(sources))
    return sources


def collect(settings: Settings, sources: list, fetcher: Fetcher,
            observed_on: date | None = None) -> list[PriceObservation]:
    """Runs every source, keeping a failure in one from ending the run."""
    # UTC rather than the operator machine's calendar, and decided once so every source in a run
    # agrees. A host a day ahead of the platform files rows AVAS reads as future-dated: it rejects
    # them outright beyond a day, and until then they are approved but never effective.
    observed_on = observed_on or datetime.now(UTC).date()
    gathered: list[PriceObservation] = []
    for source in sources:
        try:
            found = source.collect(fetcher, observed_on)
            log.info("%s produced %s observation(s)", source.name, len(found))
            gathered.extend(found)
        except RobotsDisallowed as error:
            log.warning("skipping %s: %s", source.name, error)
        except Exception as error:  # noqa: BLE001 - one bad source must not abort the run
            log.warning("%s failed: %s", source.name, error)
    return gathered


def sanitise(settings: Settings, observations: list[PriceObservation],
             materials: list[Material] | None = None) -> list[PriceObservation]:
    """Drops implausible readings and duplicates before anything reaches the review queue.

    A human reviews every row, so the filter exists to keep that queue worth reading rather than to
    make automated judgements about which price is correct. The bands are per material for exactly
    that reason: one global range wide enough to admit a ₹500 cement bag also admits a ₹500 brick,
    and a reviewer who has to throw out most of what they are shown stops reading carefully.

    A per-material cap runs alongside it, so one directory that happens to list four hundred tiles
    cannot fill the run and leave every other material uncollected.
    """
    minimum = Decimal(str(settings.minimum_price))
    maximum = Decimal(str(settings.maximum_price))
    bands = _bands(materials if materials is not None else select(settings.materials))
    kept: list[PriceObservation] = []
    seen: set[tuple] = set()
    per_material: Counter[tuple[str, str]] = Counter()
    for observation in observations:
        low, high = bands.get(_band_key(observation), (minimum, maximum))
        if not (max(low, minimum) <= observation.unit_price <= min(high, maximum)):
            log.debug("dropping out-of-range price %s for %s (%s per %s)", observation.unit_price,
                      observation.item_name, observation.category, observation.unit)
            continue
        key = (
            observation.item_name.strip().lower(),
            (observation.supplier_name or "").strip().lower(),
            observation.unit,
            observation.unit_price,
        )
        if key in seen:
            continue
        bucket = (observation.category, observation.city.strip().lower())
        if per_material[bucket] >= settings.max_observations_per_material:
            continue
        seen.add(key)
        per_material[bucket] += 1
        kept.append(observation)
        if len(kept) >= settings.max_observations_per_run:
            log.info("reached the %s observation cap for this run", settings.max_observations_per_run)
            break
    return kept


def _band_key(observation: PriceObservation) -> tuple[str, str]:
    return (observation.category.strip().upper(), observation.unit.strip().upper())


def _bands(materials: list[Material]) -> dict[tuple[str, str], tuple[Decimal, Decimal]]:
    """The plausible range for each category and unit the run is collecting.

    Two materials can share a category and unit — clay bricks and AAC blocks are both ``MASONRY``
    per ``EACH`` — so the band is the union of theirs. Narrowing it to one of them would silently
    reject the other.
    """
    bands: dict[tuple[str, str], tuple[Decimal, Decimal]] = {}
    for material in materials:
        key = (material.category.upper(), material.unit.upper())
        low, high = bands.get(key, (material.floor, material.ceiling))
        bands[key] = (min(low, material.floor), max(high, material.ceiling))
    return bands


def run(settings: Settings, sources: list | None = None,
        fetcher: Fetcher | None = None, client: AvasClient | None = None) -> SubmissionResult:
    run_id = build_run_id()
    owned_fetcher = fetcher is None
    owned_client = client is None
    active_fetcher = fetcher or Fetcher(settings)
    try:
        gathered = collect(settings, sources or default_sources(settings), active_fetcher)
        observations = sanitise(settings, gathered)
        log.info("run %s: %s observation(s) ready for review", run_id, len(observations))
        active_client = client or AvasClient(settings)
        try:
            result = active_client.submit_all(observations, run_id)
        finally:
            if owned_client:
                active_client.close()
        log.info("run %s: %s accepted, %s rejected", run_id, result.accepted_count, result.rejected_count)
        return result
    finally:
        if owned_fetcher:
            active_fetcher.close()
