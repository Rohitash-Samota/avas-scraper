"""Downloader policies beyond Scrapy's defaults."""

from __future__ import annotations

import random
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

from scrapy.downloadermiddlewares.retry import RetryMiddleware
from scrapy.http import Request, Response


def retry_after_seconds(value: bytes | str | None, now: datetime | None = None) -> float | None:
    """Parse either Retry-After form without accepting negative waits."""

    if value is None:
        return None
    text = value.decode("latin-1") if isinstance(value, bytes) else value
    text = text.strip()
    if text.isdigit():
        return float(text)
    try:
        target = parsedate_to_datetime(text)
    except (TypeError, ValueError, OverflowError):
        return None
    if target.tzinfo is None:
        target = target.replace(tzinfo=UTC)
    current = now or datetime.now(UTC)
    return max(0.0, (target - current).total_seconds())


class PoliteRetryMiddleware(RetryMiddleware):
    """Add non-blocking exponential backoff and Retry-After support to normal retries."""

    def __init__(self, settings: Any) -> None:
        super().__init__(settings)
        self.backoff_base = settings.getfloat("AVAS_RETRY_BACKOFF_BASE", 1.0)
        self.backoff_max = settings.getfloat("AVAS_RETRY_BACKOFF_MAX", 60.0)
        self.retry_after_max = settings.getfloat("AVAS_RETRY_AFTER_MAX", 300.0)

    def process_response(self, request: Request, response: Response):
        request.meta["_avas_retry_after"] = retry_after_seconds(response.headers.get("Retry-After"))
        return super().process_response(request, response)

    def _retry(self, request: Request, reason: Any):
        retry_request = super()._retry(request, reason)
        explicit = request.meta.pop("_avas_retry_after", None)
        if retry_request is None:
            return None
        retry_request.meta.pop("_avas_retry_after", None)
        retry_number = int(retry_request.meta.get("retry_times", 1))
        if explicit is not None:
            delay = min(float(explicit), self.retry_after_max)
        else:
            ceiling = min(self.backoff_max, self.backoff_base * (2 ** (retry_number - 1)))
            delay = ceiling + random.uniform(0, min(ceiling / 4, 1.0))
        if delay <= 0:
            return retry_request

        # Importing the installed reactor at module import time prevents Scrapy from selecting its
        # configured reactor.  By this point the crawler has installed it.
        from twisted.internet import reactor
        from twisted.internet.task import deferLater

        self.crawler.stats.inc_value("retry/backoff_count")
        self.crawler.stats.inc_value("retry/backoff_seconds", delay)
        return deferLater(reactor, delay, lambda: retry_request)
