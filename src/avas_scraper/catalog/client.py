"""Posts collected products into the AVAS catalogue.

Batched, because a crawl produces thousands of products and one request per product turns a run
into an afternoon of round trips. The platform de-duplicates on the collector's fingerprint, so a
batch that is resent — after a timeout, or by a scheduled run reading the same site again — updates
rows rather than duplicating them, which is what makes retrying safe.

As on the pricing side, the collector authenticates as an administrator and still approves nothing.
Products land PENDING and an administrator decides whether they are published.
"""

from __future__ import annotations

import logging

import httpx

from ..config import Settings
from .product import NormalisedProduct

log = logging.getLogger(__name__)

INGEST_PATH = "/api/v1/admin/catalog/products"


class CatalogSubmissionResult:
    """What one run's submission phase did."""

    def __init__(self) -> None:
        self.created = 0
        self.updated = 0
        self.rejected = 0
        self.rejections: list[tuple[str, str]] = []
        self.failed_batches: list[tuple[int, str]] = []

    @property
    def accepted_count(self) -> int:
        return self.created + self.updated

    def __str__(self) -> str:
        return (f"created={self.created} updated={self.updated} rejected={self.rejected} "
                f"failed_batches={len(self.failed_batches)}")


class CatalogClient:
    def __init__(self, settings: Settings, client: httpx.Client | None = None) -> None:
        if not settings.api_token and not settings.dry_run:
            raise ValueError(
                "AVAS_SCRAPER_API_TOKEN is required to submit collected products; "
                "set AVAS_SCRAPER_DRY_RUN=true to preview a run instead")
        self._settings = settings
        self._client = client or httpx.Client(
            base_url=settings.api_base_url.rstrip("/"),
            headers={
                "Authorization": f"Bearer {settings.api_token}",
                "X-Active-Role": settings.api_role,
                "Content-Type": "application/json",
                "User-Agent": settings.user_agent,
            },
            timeout=settings.api_timeout_seconds,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> CatalogClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def submit_all(self, products: list[NormalisedProduct], run_id: str) -> CatalogSubmissionResult:
        result = CatalogSubmissionResult()
        size = max(1, min(self._settings.catalog_batch_size, 500))
        for start in range(0, len(products), size):
            batch = products[start:start + size]
            body = {
                "collectorRunId": run_id,
                "products": [product.to_ingest() for product in batch],
            }
            if self._settings.dry_run:
                log.info("DRY RUN would submit %s product(s), first: %s",
                         len(batch), batch[0].name if batch else "-")
                result.created += len(batch)
                continue
            try:
                response = self._client.post(INGEST_PATH, json=body)
                response.raise_for_status()
                payload = response.json()
                result.created += int(payload.get("created", 0))
                result.updated += int(payload.get("updated", 0))
                result.rejected += int(payload.get("rejected", 0))
                for rejection in payload.get("rejections", []) or []:
                    result.rejections.append(
                        (rejection.get("productUrl", ""), rejection.get("reason", "")))
            except httpx.HTTPStatusError as error:
                detail = _detail(error.response)
                log.warning("AVAS rejected a batch of %s product(s): %s", len(batch), detail)
                result.failed_batches.append((len(batch), detail))
            except httpx.HTTPError as error:
                # The batch is recoverable: fingerprints are stable, so the next run resubmits it
                # and the platform treats it as an update.
                log.warning("could not submit a batch of %s product(s): %s", len(batch), error)
                result.failed_batches.append((len(batch), str(error)))
        return result


def _detail(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return f"HTTP {response.status_code}"
    return payload.get("message") or payload.get("detail") or f"HTTP {response.status_code}"
