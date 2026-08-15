"""Run orchestration: collect, sanity-filter, de-duplicate, submit."""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime
from decimal import Decimal

from .client import AvasClient, SubmissionResult
from .config import Settings
from .fetcher import Fetcher, RobotsDisallowed
from .models import PriceObservation
from .sources.google_cse import GoogleSearchSource
from .sources.indiamart import DEFAULT_URL, IndiaMartSource

log = logging.getLogger(__name__)


def build_run_id(prefix: str = "collect") -> str:
    return f"{prefix}-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}"


def default_sources(settings: Settings) -> list:
    sources: list = [IndiaMartSource(DEFAULT_URL, city="Jaipur", category="BRICK")]
    if settings.google_enabled():
        sources.append(GoogleSearchSource(
            api_key=settings.google_api_key,
            cse_id=settings.google_cse_id,
            query="red clay bricks price per 1000 Jaipur",
            city="Jaipur",
            category="BRICK",
        ))
    else:
        log.info("Google source disabled: set AVAS_SCRAPER_GOOGLE_API_KEY and "
                 "AVAS_SCRAPER_GOOGLE_CSE_ID to enable it")
    return sources


def collect(settings: Settings, sources: list, fetcher: Fetcher,
            observed_on: date | None = None) -> list[PriceObservation]:
    """Runs every source, keeping a failure in one from ending the run."""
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


def sanitise(settings: Settings, observations: list[PriceObservation]) -> list[PriceObservation]:
    """Drops implausible readings and duplicates before anything reaches the review queue.

    A human reviews every row, so the filter exists to keep that queue worth reading rather than to
    make automated judgements about which price is correct.
    """
    minimum = Decimal(str(settings.minimum_price))
    maximum = Decimal(str(settings.maximum_price))
    kept: list[PriceObservation] = []
    seen: set[tuple] = set()
    for observation in observations:
        if not (minimum <= observation.unit_price <= maximum):
            log.debug("dropping out-of-range price %s for %s",
                      observation.unit_price, observation.item_name)
            continue
        key = (
            observation.item_name.strip().lower(),
            (observation.supplier_name or "").strip().lower(),
            observation.unit,
            observation.unit_price,
        )
        if key in seen:
            continue
        seen.add(key)
        kept.append(observation)
        if len(kept) >= settings.max_observations_per_run:
            log.info("reached the %s observation cap for this run", settings.max_observations_per_run)
            break
    return kept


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
