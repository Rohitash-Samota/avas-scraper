"""Command-line entry point for crawl, retry and export batch jobs."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO
from uuid import uuid4

from .config import SourceConfig, load_source_config
from .storage import SQLiteRepository


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="avas-product-db",
        description="Crawl reviewed public construction-material catalogues into SQLite.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    validate = commands.add_parser("validate-source", help="validate a source JSON without crawling")
    validate.add_argument("--source", required=True, help="path to the source JSON configuration")

    for name, help_text in (
        ("crawl", "run recursive category and product discovery"),
        ("retry-failures", "retry durable transient failures from an earlier crawl"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--source", required=True, help="path to the source JSON configuration")
        command.add_argument("--database", required=True, help="SQLite catalogue path")
        command.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    retry = commands.choices["retry-failures"]
    retry.add_argument("--limit", type=int, default=None, help="maximum pending transient URLs")

    export = commands.add_parser("export", help="export current normalized products and listings")
    export.add_argument("--database", required=True, help="SQLite catalogue path")
    export.add_argument("--source", default=None, help="optional source_id filter")
    export.add_argument("--format", choices=["json", "jsonl", "csv"], default="jsonl")
    export.add_argument("--output", default="-", help="output file, or - for standard output")
    return parser


def _run_id(mode: str) -> str:
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return f"{mode}_{timestamp}_{uuid4().hex[:10]}"


def _run_crawler(
    config: SourceConfig,
    *,
    database: str,
    mode: str,
    log_level: str,
    retry_entries: list[dict[str, Any]] | None = None,
) -> tuple[str, dict[str, Any]]:
    # Optional dependency: the lightweight collectors remain installable without Scrapy.
    try:
        from scrapy.crawler import CrawlerProcess
    except ImportError as exc:  # pragma: no cover - exercised only in a service-only installation
        raise RuntimeError("install the database worker with `uv sync --extra product-db`") from exc

    from .settings import crawler_settings
    from .spider import GenericConstructionSpider, log_spider_configuration

    config.validate_for_crawl()
    run_id = _run_id(mode)
    log_spider_configuration(config)
    process = CrawlerProcess(
        crawler_settings(
            config,
            database_path=database,
            run_id=run_id,
            mode=mode,
            log_level=log_level,
        )
    )
    process.crawl(
        GenericConstructionSpider,
        source_config=config,
        run_id=run_id,
        mode=mode,
        retry_entries=retry_entries,
    )
    process.start()
    with SQLiteRepository(database) as repository:
        return run_id, repository.get_run(run_id)


def _output_stream(path: str) -> tuple[TextIO, bool]:
    if path == "-":
        return sys.stdout, False
    stream = Path(path).open("w", encoding="utf-8", newline="")
    return stream, True


def _export(database: str, source: str | None, format_name: str, output: str) -> int:
    with SQLiteRepository(database) as repository:
        records = repository.export_records(source)
    stream, should_close = _output_stream(output)
    try:
        if format_name == "json":
            json.dump(records, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        elif format_name == "jsonl":
            for record in records:
                stream.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
        else:
            columns = (
                "product_id",
                "name",
                "category",
                "subcategory",
                "brand",
                "manufacturer",
                "sku",
                "model",
                "source",
                "product_url",
                "seller_name",
                "price",
                "discount_price",
                "currency",
                "unit_of_measurement",
                "stock_status",
                "observed_at",
            )
            writer = csv.DictWriter(stream, fieldnames=columns)
            writer.writeheader()
            for record in records:
                product = record["product"]
                listing = record["listing"]
                writer.writerow(
                    {
                        **{name: product.get(name) for name in columns},
                        **{name: listing.get(name) for name in columns},
                        "observed_at": record.get("observed_at"),
                    }
                )
    finally:
        if should_close:
            stream.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "validate-source":
            config = load_source_config(args.source)
            config.validate_for_crawl()
            print(
                json.dumps(
                    {
                        "status": "valid",
                        "source": config.source_id,
                        "domains": config.allowed_domains,
                        "robotsObey": True,
                    }
                )
            )
            return 0
        if args.command == "export":
            return _export(args.database, args.source, args.format, args.output)

        config = load_source_config(args.source)
        retry_entries = None
        if args.command == "retry-failures":
            with SQLiteRepository(args.database) as repository:
                retry_entries = repository.pending_failures(
                    config.source_id,
                    retryable_only=True,
                    limit=args.limit,
                )
            if not retry_entries:
                print(json.dumps({"status": "nothing_to_retry", "source": config.source_id}))
                return 0
        run_id, result = _run_crawler(
            config,
            database=args.database,
            mode="retry" if args.command == "retry-failures" else "crawl",
            log_level=args.log_level,
            retry_entries=retry_entries,
        )
        print(
            json.dumps(
                {
                    "status": result["status"],
                    "runId": run_id,
                    "source": config.source_id,
                    "rawSnapshots": result["raw_snapshot_count"],
                    "products": result["product_count"],
                    "listings": result["listing_count"],
                    "database": args.database,
                }
            )
        )
        return 0 if result["status"] == "completed" else 2
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        parser.exit(2, f"error: {exc}\n")


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
