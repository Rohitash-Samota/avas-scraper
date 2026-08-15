"""Polite HTTP fetching: robots.txt, per-host pacing, bounded retries.

Kept separate from the source adapters so no adapter can quietly bypass it. An adapter receives a
`Fetcher` and can only reach the network through it.
"""

from __future__ import annotations

import logging
import time
import urllib.robotparser
from urllib.parse import urljoin, urlparse

import httpx

from .config import Settings

log = logging.getLogger(__name__)


class RobotsDisallowed(RuntimeError):
    """Raised when robots.txt forbids the collector from reading a URL."""


class Fetcher:
    """Rate-limited, robots-aware HTTP GET."""

    def __init__(self, settings: Settings, client: httpx.Client | None = None) -> None:
        self._settings = settings
        self._client = client or httpx.Client(
            headers={
                "User-Agent": settings.user_agent,
                "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-IN,en;q=0.9",
            },
            timeout=settings.api_timeout_seconds,
            follow_redirects=True,
        )
        self._last_request_at: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> Fetcher:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def allowed(self, url: str) -> bool:
        """Whether robots.txt permits this collector to read `url`."""
        if not self._settings.respect_robots:
            return True
        parser = self._robots_for(url)
        if parser is None:
            # A missing or unreadable robots.txt is treated as permissive, which is the documented
            # convention. An unparseable one is not silently treated as a licence to ignore it.
            return True
        return parser.can_fetch(self._settings.user_agent, url)

    def get(self, url: str, params: dict | None = None) -> httpx.Response:
        if not self.allowed(url):
            raise RobotsDisallowed(f"robots.txt disallows {url} for this collector")
        self._pace(url)
        last_error: Exception | None = None
        for attempt in range(1, self._settings.max_retries + 1):
            try:
                response = self._client.get(url, params=params)
                # 429 and 5xx are the site asking for a slower pace, not a bug to hammer through.
                if response.status_code == 429 or response.status_code >= 500:
                    raise httpx.HTTPStatusError(
                        f"retryable status {response.status_code}",
                        request=response.request,
                        response=response,
                    )
                response.raise_for_status()
                return response
            except (httpx.HTTPError, httpx.TransportError) as error:
                last_error = error
                if attempt == self._settings.max_retries:
                    break
                delay = self._settings.retry_backoff_seconds * attempt
                log.warning("fetch failed (%s/%s) for %s: %s; retrying in %.1fs",
                            attempt, self._settings.max_retries, url, error, delay)
                time.sleep(delay)
        raise RuntimeError(f"Could not fetch {url}: {last_error}") from last_error

    def _pace(self, url: str) -> None:
        host = urlparse(url).netloc
        previous = self._last_request_at.get(host)
        if previous is not None:
            elapsed = time.monotonic() - previous
            remaining = self._settings.request_delay_seconds - elapsed
            if remaining > 0:
                time.sleep(remaining)
        self._last_request_at[host] = time.monotonic()

    def _robots_for(self, url: str) -> urllib.robotparser.RobotFileParser | None:
        parsed = urlparse(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if origin in self._robots:
            return self._robots[origin]
        parser: urllib.robotparser.RobotFileParser | None = urllib.robotparser.RobotFileParser()
        try:
            response = self._client.get(urljoin(origin, "/robots.txt"))
            if response.status_code >= 400:
                parser = None
            else:
                parser.parse(response.text.splitlines())
        except (httpx.HTTPError, httpx.TransportError) as error:
            log.warning("robots.txt unavailable for %s (%s); proceeding under the permissive default",
                        origin, error)
            parser = None
        self._robots[origin] = parser
        return parser
