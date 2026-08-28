"""Scrapy settings assembled from a reviewed source configuration."""

from __future__ import annotations

from typing import Any

from .config import SourceConfig


def crawler_settings(
    config: SourceConfig,
    *,
    database_path: str,
    run_id: str,
    mode: str,
    log_level: str = "INFO",
) -> dict[str, Any]:
    settings: dict[str, Any] = {
        "BOT_NAME": "avas-construction-catalog",
        "USER_AGENT": config.user_agent,
        "ROBOTSTXT_OBEY": True,
        "ROBOTSTXT_USER_AGENT": config.user_agent,
        "COOKIES_ENABLED": False,
        "TELNETCONSOLE_ENABLED": False,
        "DOWNLOAD_DELAY": config.delay_seconds,
        "RANDOMIZE_DOWNLOAD_DELAY": True,
        "CONCURRENT_REQUESTS_PER_DOMAIN": config.concurrent_requests_per_domain,
        "CONCURRENT_REQUESTS": max(config.concurrent_requests_per_domain, 2),
        "DOWNLOAD_TIMEOUT": config.timeout_seconds,
        "DOWNLOAD_MAXSIZE": config.max_response_bytes,
        "DOWNLOAD_WARNSIZE": config.max_response_bytes,
        "REDIRECT_MAX_TIMES": 5,
        "AUTOTHROTTLE_ENABLED": True,
        "AUTOTHROTTLE_START_DELAY": config.delay_seconds,
        "AUTOTHROTTLE_MAX_DELAY": max(config.delay_seconds * 30, 30.0),
        "AUTOTHROTTLE_TARGET_CONCURRENCY": float(config.concurrent_requests_per_domain),
        "RETRY_ENABLED": True,
        "RETRY_TIMES": config.retry_times,
        "RETRY_HTTP_CODES": [408, 425, 429, 500, 502, 503, 504, 522, 524],
        "AVAS_RETRY_BACKOFF_BASE": max(config.delay_seconds, 0.5),
        "AVAS_RETRY_BACKOFF_MAX": max(config.delay_seconds * 30, 60.0),
        "AVAS_RETRY_AFTER_MAX": 300.0,
        "DOWNLOADER_MIDDLEWARES": {
            "scrapy.downloadermiddlewares.retry.RetryMiddleware": None,
            "avas_scraper.product_database.middlewares.PoliteRetryMiddleware": 550,
        },
        "ITEM_PIPELINES": {
            "avas_scraper.product_database.pipeline.ConstructionProductPipeline": 300
        },
        "AVAS_SCRAPER_DATABASE": database_path,
        "AVAS_SCRAPER_RUN_ID": run_id,
        "AVAS_SCRAPER_MODE": mode,
        "LOG_LEVEL": log_level,
        "LOG_FORMAT": "%(asctime)s %(levelname)s %(name)s %(message)s",
        "REQUEST_FINGERPRINTER_IMPLEMENTATION": "2.7",
    }
    if config.max_pages is not None:
        settings["CLOSESPIDER_PAGECOUNT"] = config.max_pages
    return settings
