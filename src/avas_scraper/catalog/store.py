"""On-disk record of what a run collected, kept alongside what was submitted.

Three files per run, all JSON Lines so a partly-written run is still readable:

``raw.jsonl``
    The collector's verbatim reading of each page. Written because a normaliser is only as good as
    today's rules — when a mapping turns out wrong, these can be replayed instead of the source
    sites being crawled again for data already fetched once.

``products.jsonl``
    The normalised products, in the shape the platform stores. This is what gets submitted.

``failures.jsonl``
    Every URL that could not be read and why, so a run's misses are retryable rather than lost. A
    crawl that quietly returns fewer products looks exactly like a site that has fewer products.

The fingerprint index persists across runs, which is what lets a scheduled crawl tell "seen before"
from "new" without asking the platform about every product it has ever collected.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .crawler import CrawlResult, FailedUrl
from .product import NormalisedProduct

log = logging.getLogger(__name__)


class CatalogStore:
    """Writes one run's output under ``<root>/<run_id>/`` and maintains the seen-product index."""

    def __init__(self, root: Path | str, run_id: str) -> None:
        self.root = Path(root)
        self.run_id = run_id
        self.run_dir = self.root / run_id
        self.index_path = self.root / "seen-fingerprints.txt"

    def prepare(self) -> None:
        self.run_dir.mkdir(parents=True, exist_ok=True)

    # --- writing --------------------------------------------------------------------------

    def write_result(self, result: CrawlResult) -> None:
        self.prepare()
        self._append(self.run_dir / "products.jsonl",
                     (_product_row(product) for product in result.products))
        self._append(self.run_dir / "raw.jsonl",
                     (_raw_row(product, result.site) for product in result.products))
        self.write_failures(result.failures)

    def write_failures(self, failures: list[FailedUrl]) -> None:
        if not failures:
            return
        self.prepare()
        self._append(self.run_dir / "failures.jsonl", ({
            "url": failure.url,
            "site": failure.site,
            "stage": failure.stage,
            "reason": failure.reason,
            "failed_at": datetime.now(UTC).isoformat(),
        } for failure in failures))

    def write_summary(self, summary: dict[str, Any]) -> None:
        self.prepare()
        (self.run_dir / "summary.json").write_text(
            json.dumps(summary, indent=2, default=str), encoding="utf-8")

    @staticmethod
    def _append(path: Path, rows) -> None:
        with path.open("a", encoding="utf-8") as handle:
            for row in rows:
                handle.write(json.dumps(row, default=str, ensure_ascii=False))
                handle.write("\n")

    # --- the cross-run index ---------------------------------------------------------------

    def known_fingerprints(self) -> set[str]:
        """Products earlier runs already collected.

        Absent or unreadable, this returns empty rather than failing: the platform de-duplicates on
        the same fingerprint, so a lost index costs a re-submission that turns into an update, not
        a duplicate product.
        """
        if not self.index_path.exists():
            return set()
        try:
            return {line.strip() for line in self.index_path.read_text(encoding="utf-8").splitlines()
                    if line.strip()}
        except OSError as error:
            log.warning("could not read the fingerprint index (%s); treating every product as new",
                        error)
            return set()

    def remember(self, products: list[NormalisedProduct]) -> None:
        if not products:
            return
        self.root.mkdir(parents=True, exist_ok=True)
        with self.index_path.open("a", encoding="utf-8") as handle:
            for product in products:
                handle.write(f"{product.fingerprint}\n")

    def failed_urls(self, run_id: str | None = None) -> list[dict[str, Any]]:
        """Reads back a run's failures so they can be retried."""
        path = (self.root / (run_id or self.run_id)) / "failures.jsonl"
        if not path.exists():
            return []
        rows: list[dict[str, Any]] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                # A half-written final line is what an interrupted run leaves behind. The rest of
                # the file is still worth reading.
                log.debug("skipping an unreadable failure row in %s", path)
        return rows


def _product_row(product: NormalisedProduct) -> dict[str, Any]:
    row = product.model_dump(mode="json")
    # The raw payload has a file of its own; repeating it here would double the run's size on disk
    # for no extra information.
    row.pop("raw", None)
    return row


def _raw_row(product: NormalisedProduct, site: str) -> dict[str, Any]:
    return {
        "fingerprint": product.fingerprint,
        "source_site": site,
        "product_url": product.product_url,
        "collected_at": datetime.now(UTC).isoformat(),
        "payload": product.raw,
    }
