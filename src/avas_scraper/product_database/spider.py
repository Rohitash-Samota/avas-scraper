"""Reusable Scrapy spider; a source adapter supplies only scope and selectors."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Iterable, Mapping
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import scrapy
from scrapy import Request
from scrapy.http import HtmlResponse, Response

from .adapter import GenericSiteAdapter, access_restriction_reason, clean_text
from .config import SourceConfig
from .taxonomy import is_construction_product

_TRACKING_PARAMETERS = {
    "dclid",
    "fbclid",
    "gclid",
    "gbraid",
    "mc_cid",
    "mc_eid",
    "msclkid",
    "ref",
    "referrer",
    "source",
    "wbraid",
}
_RETRYABLE_STATUSES = {408, 425, 429, 500, 502, 503, 504, 522, 524}


def canonical_request_url(url: str, keep_query_parameters: list[str] | None = None) -> str:
    """Canonicalize scheduling URLs without erasing product-variant parameters."""

    parts = urlsplit(url)
    hostname = (parts.hostname or "").lower()
    port = parts.port
    if (parts.scheme.lower(), port) in {("http", 80), ("https", 443)}:
        port = None
    host = hostname if port is None else f"{hostname}:{port}"
    query = []
    allowed = set(keep_query_parameters) if keep_query_parameters is not None else None
    for name, value in parse_qsl(parts.query, keep_blank_values=True):
        lowered = name.casefold()
        if lowered.startswith("utm_") or lowered in _TRACKING_PARAMETERS:
            continue
        if allowed is not None and name not in allowed:
            continue
        query.append((name, value))
    query.sort()
    path = parts.path or "/"
    return urlunsplit((parts.scheme.lower(), host, path, urlencode(query, doseq=True), ""))


class GenericConstructionSpider(scrapy.Spider):
    """Recursively discovers reviewed public category pages and construction products."""

    name = "avas_construction_products"

    def __init__(
        self,
        *,
        source_config: SourceConfig,
        run_id: str,
        mode: str = "crawl",
        retry_entries: Iterable[Mapping[str, Any]] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        source_config.validate_for_crawl()
        self.source_config = source_config
        self.run_id = run_id
        self.mode = mode
        self.retry_entries = list(retry_entries or [])
        self.allowed_domains = list(source_config.allowed_domains)
        self.adapter = GenericSiteAdapter(source_config)

    def _in_scope(self, url: str) -> bool:
        try:
            parts = urlsplit(url)
            hostname = (parts.hostname or "").lower()
        except ValueError:
            return False
        return (
            parts.scheme in {"http", "https"}
            and parts.username is None
            and any(
                hostname == domain or hostname.endswith(f".{domain}")
                for domain in self.source_config.allowed_domains
            )
        )

    def _url(self, url: str) -> str | None:
        if not self._in_scope(url):
            return None
        try:
            return canonical_request_url(url, self.source_config.keep_query_parameters)
        except ValueError:
            return None

    def _related(self, *parts: str) -> bool:
        haystack = " ".join(part for part in parts if part).casefold()
        if any(term in haystack for term in self.source_config.exclude_terms):
            return False
        if any(term in haystack for term in self.source_config.include_terms):
            return True
        return is_construction_product(haystack)

    def _request(
        self,
        url: str,
        *,
        stage: str,
        callback: Any,
        category_path: list[str] | None = None,
        construction_context: bool = False,
        discovery_depth: int = 0,
    ) -> Request | None:
        canonical = self._url(url)
        if canonical is None:
            self.logger.warning("out_of_scope_url_skipped url=%s", url)
            return None
        return Request(
            canonical,
            callback=callback,
            errback=self.request_failed,
            headers=self.source_config.extra_request_headers,
            meta={
                "source": self.source_config.source_id,
                "stage": stage,
                "category_path": list(category_path or []),
                "construction_context": construction_context,
                "discovery_depth": discovery_depth,
                "download_maxsize": self.source_config.max_response_bytes,
                "download_warnsize": self.source_config.max_response_bytes,
            },
        )

    async def start(self) -> AsyncIterator[Request]:
        if self.retry_entries:
            for entry in self.retry_entries:
                stage = str(entry.get("stage") or "discovery")
                callback = self.parse_product if stage in {"detail", "product"} else self.parse_discovery
                request = self._request(str(entry["url"]), stage=stage, callback=callback)
                if request is not None:
                    yield request
            return

        for url in self.source_config.start_urls:
            request = self._request(
                url,
                stage="discovery",
                callback=self.parse_discovery,
                construction_context=self.source_config.start_urls_are_construction_categories,
            )
            if request is not None:
                yield request

    @staticmethod
    def _success_item(response: Response, stage: str) -> dict[str, Any]:
        return {
            "_kind": "request_success",
            "source": response.meta["source"],
            "url": response.url,
            "stage": stage,
        }

    @staticmethod
    def _failure_item(
        *,
        source: str,
        url: str,
        stage: str,
        error: str,
        status_code: int | None = None,
        attempts: int = 1,
        retryable: bool = False,
    ) -> dict[str, Any]:
        return {
            "_kind": "failure",
            "source": source,
            "url": url,
            "stage": stage,
            "error": error[:2_000],
            "status_code": status_code,
            "attempts": attempts,
            "retryable": retryable,
        }

    def _access_failure(self, response: HtmlResponse, stage: str) -> dict[str, Any] | None:
        reason = access_restriction_reason(response)
        if reason is None:
            return None
        return self._failure_item(
            source=self.source_config.source_id,
            url=response.url,
            stage=stage,
            error=reason,
            status_code=response.status,
            attempts=int(response.meta.get("retry_times", 0)) + 1,
            retryable=False,
        )

    def parse_discovery(self, response: Response):
        if not isinstance(response, HtmlResponse):
            yield self._failure_item(
                source=self.source_config.source_id,
                url=response.url,
                stage="discovery",
                error=f"unsupported content type {response.headers.get('Content-Type', b'').decode()}",
                status_code=response.status,
            )
            return
        if failure := self._access_failure(response, "discovery"):
            yield failure
            return

        yield self._success_item(response, "discovery")
        discovery = self.adapter.discover(response)
        inherited_path = list(response.meta.get("category_path", []))
        inherited_context = bool(response.meta.get("construction_context", False))
        depth = int(response.meta.get("discovery_depth", 0))

        for link in discovery.categories:
            label = clean_text(link.label) or ""
            category_path = [*inherited_path, label] if label else inherited_path
            related = inherited_context or self._related(label, link.url, *inherited_path)
            if not related and depth >= self.source_config.category_probe_depth:
                continue
            request = self._request(
                link.url,
                stage="discovery",
                callback=self.parse_discovery,
                category_path=category_path,
                construction_context=related,
                discovery_depth=depth + 1,
            )
            if request is not None:
                yield request

        for link in discovery.pagination:
            request = self._request(
                link.url,
                stage="discovery",
                callback=self.parse_discovery,
                category_path=inherited_path,
                construction_context=inherited_context,
                discovery_depth=depth,
            )
            if request is not None:
                yield request

        for link in discovery.products:
            related = inherited_context or self._related(link.label, link.url, *inherited_path)
            if not related:
                continue
            request = self._request(
                link.url,
                stage="product",
                callback=self.parse_product,
                category_path=inherited_path,
                construction_context=related,
                discovery_depth=depth,
            )
            if request is not None:
                yield request

    def parse_product(self, response: Response):
        if not isinstance(response, HtmlResponse):
            yield self._failure_item(
                source=self.source_config.source_id,
                url=response.url,
                stage="product",
                error=f"unsupported content type {response.headers.get('Content-Type', b'').decode()}",
                status_code=response.status,
            )
            return
        if failure := self._access_failure(response, "product"):
            yield failure
            return
        try:
            raw = self.adapter.parse_product(
                response,
                inherited_category_path=list(response.meta.get("category_path", [])),
                construction_context=bool(response.meta.get("construction_context", False)),
            )
        except Exception as exc:  # one malformed product must not terminate the source crawl
            self.logger.exception("product_parse_failed url=%s", response.url)
            yield self._failure_item(
                source=self.source_config.source_id,
                url=response.url,
                stage="product",
                error=f"{type(exc).__name__}: {exc}",
                status_code=response.status,
                attempts=int(response.meta.get("retry_times", 0)) + 1,
            )
            return
        raw["_kind"] = "raw_product"
        yield raw

    def request_failed(self, failure: Any):
        request = failure.request
        response = getattr(failure.value, "response", None)
        status_code = getattr(response, "status", None)
        error = f"{type(failure.value).__name__}: {failure.value}"
        retryable = status_code in _RETRYABLE_STATUSES or any(
            name in type(failure.value).__name__.casefold()
            for name in ("timeout", "dns", "connection", "temporarily")
        )
        yield self._failure_item(
            source=self.source_config.source_id,
            url=request.url,
            stage=str(request.meta.get("stage", "discovery")),
            error=error,
            status_code=status_code,
            attempts=int(request.meta.get("retry_times", 0)) + 1,
            retryable=retryable,
        )


def log_spider_configuration(config: SourceConfig) -> None:
    logging.getLogger(__name__).info(
        "scraper_source_configured source=%s domains=%s starts=%d delay=%.2fs robots=true",
        config.source_id,
        ",".join(config.allowed_domains),
        len(config.start_urls),
        config.delay_seconds,
    )
