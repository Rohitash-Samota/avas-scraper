"""Run orchestration for a catalogue crawl: crawl, store, submit.

One run reads every enabled site, writes what it found to disk before it tries to submit anything,
and only then posts to AVAS. That order matters: the crawl is the expensive, site-affecting part,
and a platform that is down should not cost a site a second crawl. The stored run can be resubmitted
as it stands.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from ..config import Settings
from ..fetcher import Fetcher
from .client import CatalogClient, CatalogSubmissionResult
from .crawler import Crawler
from .product import NormalisedProduct
from .site import SiteProfile
from .sites import PROFILES, adapter_for, available_sites
from .store import CatalogStore

log = logging.getLogger(__name__)


def build_run_id(prefix: str = "catalog") -> str:
    return f"{prefix}-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}"


def selected_profiles(settings: Settings) -> list[SiteProfile]:
    """The sites this run will read, with terms consent applied.

    An unknown site name fails the run rather than collecting nothing, for the same reason an
    unknown material code does on the pricing side: a run that silently found nothing looks exactly
    like one that was blocked.

    ``catalog_terms_reviewed`` is how an operator records that they have read a site's terms. It is
    separate from naming the site to crawl on purpose — selecting a site is an operational choice,
    and confirming its terms is a different one that someone has to make deliberately.
    """
    names = [name.strip().lower() for name in settings.catalog_sites if name and name.strip()]
    if not names:
        names = [key for key, profile in PROFILES.items() if profile.terms_reviewed]
        if not names:
            log.warning(
                "no site has been enabled. Review a site's terms of service, then name it in "
                "AVAS_SCRAPER_CATALOG_SITES and in AVAS_SCRAPER_CATALOG_TERMS_REVIEWED. "
                "Known sites: %s", ", ".join(available_sites()))
            return []

    consented = {name.strip().lower() for name in settings.catalog_terms_reviewed if name.strip()}
    unknown = [name for name in names if name not in PROFILES]
    if unknown:
        raise ValueError(
            f"Unknown site(s): {', '.join(unknown)}. Known sites: {', '.join(available_sites())}")

    profiles: list[SiteProfile] = []
    for name in names:
        profile = PROFILES[name]
        if not profile.terms_reviewed and name not in consented:
            log.warning(
                "skipping %s: its terms of service have not been reviewed. Add it to "
                "AVAS_SCRAPER_CATALOG_TERMS_REVIEWED once you have confirmed automated catalogue "
                "collection is permitted.", name)
            continue
        if not profile.terms_reviewed:
            # Consent given per run rather than in the registry. Recorded on the profile so the
            # crawler's own check sees it, and logged so the decision is visible in the run.
            log.info("%s enabled for this run by AVAS_SCRAPER_CATALOG_TERMS_REVIEWED", name)
            profile = _with_terms_reviewed(profile)
        profiles.append(_with_budget(profile, settings))
    return profiles


def _with_terms_reviewed(profile: SiteProfile) -> SiteProfile:
    import dataclasses
    return dataclasses.replace(
        profile,
        terms_reviewed=True,
        terms_note=f"{profile.terms_note} Enabled per run by the operator.".strip())


def _with_budget(profile: SiteProfile, settings: Settings) -> SiteProfile:
    """Applies the run's caps, which are the operator's and override the profile's own."""
    import dataclasses
    changes: dict[str, object] = {}
    if settings.catalog_max_depth is not None:
        changes["max_depth"] = settings.catalog_max_depth
    if settings.catalog_max_pages_per_category is not None:
        changes["max_pages_per_category"] = settings.catalog_max_pages_per_category
    if settings.catalog_max_products_per_site is not None:
        changes["max_products"] = settings.catalog_max_products_per_site
    return dataclasses.replace(profile, **changes) if changes else profile


def run(settings: Settings, fetcher: Fetcher | None = None,
        client: CatalogClient | None = None) -> CatalogSubmissionResult:
    run_id = build_run_id()
    store = CatalogStore(settings.catalog_output_dir, run_id)
    owned_fetcher = fetcher is None
    active_fetcher = fetcher or Fetcher(settings)

    collected: list[NormalisedProduct] = []
    summaries: list[str] = []
    try:
        for profile in selected_profiles(settings):
            adapter = adapter_for(profile.key, profile)
            try:
                result = Crawler(adapter, active_fetcher,
                                 follow_details=settings.catalog_follow_detail_pages).crawl()
            except PermissionError as error:
                log.warning("%s", error)
                continue
            except Exception as error:  # noqa: BLE001 - one site must not end the run
                log.warning("crawl of %s failed: %s", profile.key, error)
                continue
            store.write_result(result)
            summaries.append(result.summary())
            collected.extend(result.products)
    finally:
        if owned_fetcher:
            active_fetcher.close()

    products = _deduplicate(collected)
    log.info("run %s: %s product(s) ready to submit", run_id, len(products))

    active_client = client or CatalogClient(settings)
    try:
        submission = active_client.submit_all(products, run_id)
    finally:
        if client is None:
            active_client.close()

    store.remember(products)
    store.write_summary({
        "run_id": run_id,
        "collected": len(products),
        "created": submission.created,
        "updated": submission.updated,
        "rejected": submission.rejected,
        "failed_batches": submission.failed_batches,
        "sites": summaries,
    })
    log.info("run %s: %s", run_id, submission)
    return submission


def _deduplicate(products: list[NormalisedProduct]) -> list[NormalisedProduct]:
    """Collapses products seen through more than one site in this run.

    Within one site the crawler has already done this. Across sites the same fingerprint cannot
    occur — it is keyed on the site — so this only ever catches an overlap between two profiles
    pointed at the same host, which is exactly the case a run should not double-submit.
    """
    kept: dict[str, NormalisedProduct] = {}
    for product in products:
        existing = kept.get(product.fingerprint)
        if existing is None or product.fact_count() > existing.fact_count():
            kept[product.fingerprint] = product
    return list(kept.values())
