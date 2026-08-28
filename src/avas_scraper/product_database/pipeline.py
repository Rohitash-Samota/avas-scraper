"""Validation, normalization, deduplication and persistence pipeline."""

from __future__ import annotations

import logging
from typing import Any

from pydantic import ValidationError

from .models import RawProduct
from .normalize import normalize_raw_product
from .storage import SQLiteRepository
from .taxonomy import TAXONOMY_VERSION

logger = logging.getLogger(__name__)


class ConstructionProductPipeline:
    """Convert raw adapter output into an idempotent product and listing observation."""

    def __init__(self, database_path: str, run_id: str, mode: str, crawler: Any | None = None) -> None:
        self.database_path = database_path
        self.run_id = run_id
        self.mode = mode
        self.crawler = crawler
        self.repository: SQLiteRepository | None = None

    @classmethod
    def from_crawler(cls, crawler: Any) -> ConstructionProductPipeline:
        return cls(
            database_path=crawler.settings.get("AVAS_SCRAPER_DATABASE"),
            run_id=crawler.settings.get("AVAS_SCRAPER_RUN_ID"),
            mode=crawler.settings.get("AVAS_SCRAPER_MODE", "crawl"),
            crawler=crawler,
        )

    def _spider(self) -> Any:
        if self.crawler is None or self.crawler.spider is None:
            raise RuntimeError("scraper pipeline has not been attached to a crawler spider")
        return self.crawler.spider

    def open_spider(self) -> None:
        spider = self._spider()
        self.repository = SQLiteRepository(self.database_path)
        self.repository.begin_run(
            spider.source_config.source_id,
            run_id=self.run_id,
            metadata={
                "mode": self.mode,
                "taxonomy_version": TAXONOMY_VERSION,
                "start_urls": spider.source_config.start_urls,
                "allowed_domains": spider.source_config.allowed_domains,
                "terms_reviewed_at": spider.source_config.compliance.reviewed_at,
            },
        )

    def _repository(self) -> SQLiteRepository:
        if self.repository is None:
            raise RuntimeError("scraper repository has not been opened")
        return self.repository

    def _record_item_failure(
        self,
        item: dict[str, Any],
        *,
        stage: str,
        error: str,
        retryable: bool = False,
    ) -> None:
        spider = self._spider()
        source = str(item.get("source") or spider.source_config.source_id)
        url = str(item.get("product_url") or item.get("product_page_url") or item.get("url") or "")
        if not url:
            # Failed URL storage intentionally requires a URL.  Retain the failure in crawl stats
            # when malformed adapter output did not carry one.
            spider.crawler.stats.inc_value("avas/failures_without_url")
            logger.error("scraper_item_failure_without_url source=%s stage=%s error=%s", source, stage, error)
            return
        self._repository().record_failure(
            source,
            url,
            stage,
            error,
            status_code=item.get("status_code") or item.get("response_status"),
            attempts=max(1, int(item.get("attempts", 1))),
            retryable=retryable,
        )

    def process_item(self, item: Any) -> Any:
        spider = self._spider()
        payload = dict(item)
        kind = payload.pop("_kind", "raw_product")
        repository = self._repository()

        if kind == "failure":
            repository.record_failure(
                str(payload["source"]),
                str(payload["url"]),
                str(payload["stage"]),
                str(payload["error"]),
                status_code=payload.get("status_code"),
                attempts=max(1, int(payload.get("attempts", 1))),
                retryable=bool(payload.get("retryable", False)),
            )
            spider.crawler.stats.inc_value("avas/failed_urls")
            return item

        if kind == "request_success":
            resolved = repository.resolve_failure(
                str(payload["source"]),
                str(payload["url"]),
                str(payload["stage"]),
            )
            if resolved:
                spider.crawler.stats.inc_value("avas/resolved_failures", resolved)
            return item

        if not payload.get("currency") and spider.source_config.default_currency:
            payload["currency"] = spider.source_config.default_currency
        try:
            raw = RawProduct.model_validate(payload)
        except ValidationError as exc:
            self._record_item_failure(payload, stage="validation", error=str(exc))
            spider.crawler.stats.inc_value("avas/invalid_products")
            return item
        if not raw.product_page_url or not raw.product_name:
            missing = "product URL" if not raw.product_page_url else "product name"
            self._record_item_failure(
                payload,
                stage="validation",
                error=f"required {missing} was not found on the public product page",
            )
            spider.crawler.stats.inc_value("avas/invalid_products")
            return item

        try:
            record = normalize_raw_product(raw)
            if not record.classification.construction_related:
                spider.crawler.stats.inc_value("avas/non_construction_products")
                return item
            repository.save_observation(
                record.raw,
                record.product,
                record.listing,
                self.run_id,
            )
            # A successful current observation resolves either an old "detail" spelling or the
            # current "product" stage spelling.
            resolved = repository.resolve_failure(raw.source, raw.product_page_url)
            if resolved:
                spider.crawler.stats.inc_value("avas/resolved_failures", resolved)
            spider.crawler.stats.inc_value("avas/products_stored")
            if record.warnings:
                spider.crawler.stats.inc_value("avas/normalization_warnings", len(record.warnings))
        except Exception as exc:  # preserve the rest of a long crawl if one record is malformed
            logger.exception("product_pipeline_failed url=%s", raw.product_page_url)
            self._record_item_failure(
                payload,
                stage="normalization_or_storage",
                error=f"{type(exc).__name__}: {exc}",
                retryable=False,
            )
            spider.crawler.stats.inc_value("avas/pipeline_failures")
        return item

    def close_spider(self) -> None:
        if self.repository is None:
            return
        spider = self._spider()
        reason = str(spider.crawler.stats.get_value("finish_reason", "finished"))
        status = "completed" if reason == "finished" else "partial"
        stats = {
            key: value
            for key, value in spider.crawler.stats.get_stats().items()
            if isinstance(value, (str, int, float, bool)) or value is None
        }
        try:
            self.repository.finish_run(
                self.run_id,
                status=status,
                metadata={"finish_reason": reason, "crawler_stats": stats},
            )
        finally:
            self.repository.close()
            self.repository = None
