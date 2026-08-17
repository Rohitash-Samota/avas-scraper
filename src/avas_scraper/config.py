"""Collector configuration.

Every network-facing default here is deliberately conservative: the collector identifies itself,
honours robots.txt, and paces itself. Those are not tuning knobs to maximise throughput — they are
the terms on which it is acceptable to read someone else's site at all.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AVAS_SCRAPER_", env_file=".env", extra="ignore")

    #: AVAS platform API. Collected rows are posted here as PENDING submissions.
    api_base_url: str = "http://127.0.0.1:8080"
    #: Bearer token for an administrator. Only ADMIN may record SCRAPER-channel evidence.
    api_token: str = ""
    api_role: str = "ADMIN"
    api_timeout_seconds: float = 20.0

    #: Identifies the collector to site owners, with a contact route. Do not blank this.
    user_agent: str = "AVAS-PriceCollector/0.1 (+https://avas.com/collector; contact: ops@avas.com)"
    #: Minimum gap between requests to the same host, in seconds.
    request_delay_seconds: float = 2.0
    max_retries: int = 3
    retry_backoff_seconds: float = 2.0

    #: Honour robots.txt. Disabling this is an explicit, logged decision by the operator.
    respect_robots: bool = True

    #: Google Programmable Search. Absent credentials simply disable that source.
    google_api_key: str = ""
    google_cse_id: str = ""

    #: Cities to collect for. Each is read separately, so a rate is always local to somewhere.
    cities: list[str] = ["Jaipur"]
    #: Material codes from :mod:`avas_scraper.catalogue`; empty collects the whole catalogue.
    materials: list[str] = []

    #: Outer guard rails. Each material also carries its own plausibility band, which is the one
    #: that does the real work: a single global range cannot tell a wrong cement price from a right
    #: brick price.
    minimum_price: float = 0.5
    maximum_price: float = 10_000_000.0
    max_observations_per_run: int = 400
    #: Cap per material per city, so one busy directory cannot crowd out every other material.
    max_observations_per_material: int = 25

    #: When true, observations are printed and never posted.
    dry_run: bool = False

    def google_enabled(self) -> bool:
        return bool(self.google_api_key and self.google_cse_id)


@lru_cache
def get_settings() -> Settings:
    return Settings()
