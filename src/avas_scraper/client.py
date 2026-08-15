"""Posts collected observations into AVAS as PENDING price submissions.

The collector deliberately has no path that approves its own output. It authenticates as an
administrator because only ADMIN may record SCRAPER-channel evidence, but the rows it creates still
sit in the review queue until a human accepts them.
"""

from __future__ import annotations

import logging

import httpx

from .config import Settings
from .models import PriceObservation

log = logging.getLogger(__name__)


class SubmissionResult:
    """Outcome of one run's posting phase."""

    def __init__(self) -> None:
        self.accepted: list[str] = []
        self.rejected: list[tuple[PriceObservation, str]] = []

    @property
    def accepted_count(self) -> int:
        return len(self.accepted)

    @property
    def rejected_count(self) -> int:
        return len(self.rejected)


class AvasClient:
    def __init__(self, settings: Settings, client: httpx.Client | None = None) -> None:
        if not settings.api_token and not settings.dry_run:
            raise ValueError(
                "AVAS_SCRAPER_API_TOKEN is required to post collected evidence; "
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

    def __enter__(self) -> AvasClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def submit_all(self, observations: list[PriceObservation], collector_run_id: str) -> SubmissionResult:
        result = SubmissionResult()
        for observation in observations:
            body = observation.to_submission(collector_run_id)
            if self._settings.dry_run:
                log.info("DRY RUN would submit %s at %s per %s from %s",
                         observation.item_name, observation.unit_price, observation.unit,
                         observation.source_url)
                result.accepted.append("dry-run")
                continue
            try:
                response = self._client.post("/api/v1/pricing/submissions", json=body)
                response.raise_for_status()
                result.accepted.append(response.json().get("id", ""))
            except httpx.HTTPStatusError as error:
                detail = _detail(error.response)
                log.warning("AVAS rejected %s: %s", observation.item_name, detail)
                result.rejected.append((observation, detail))
            except httpx.HTTPError as error:
                log.warning("Could not submit %s: %s", observation.item_name, error)
                result.rejected.append((observation, str(error)))
        return result


def _detail(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return f"HTTP {response.status_code}"
    return payload.get("message") or payload.get("detail") or f"HTTP {response.status_code}"
