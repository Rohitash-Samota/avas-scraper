"""Durable, dependency-free persistence for construction product crawls.

The repository deliberately knows nothing about the crawler's Pydantic classes.  Objects only need
to expose ``model_dump(mode="json")``; mappings, dataclasses, and simple namespaces are accepted as
well, which keeps this layer usable from importers and recovery scripts.  The complete dumped value
is retained alongside indexed columns, so adding a model field never silently loses source data.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import sqlite3
import threading
from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import UUID, uuid4

_TRACKING_QUERY_KEYS = {
    "_ga",
    "_gl",
    "fbclid",
    "gclid",
    "mc_cid",
    "mc_eid",
    "ref",
    "referrer",
}


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def _timestamp(value: Any, *, default: str | None = None) -> str:
    """Return a timezone-aware, lexically sortable ISO-8601 timestamp when possible."""
    if value is None or value == "":
        return default or _utc_now()
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed = datetime.combine(value, datetime.min.time(), tzinfo=UTC)
    else:
        text = str(value).strip()
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            # A site-specific timestamp can still be valuable even if it is not ISO formatted.
            return text
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).isoformat(timespec="microseconds")


def _json_default(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return _timestamp(value)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (Path, UUID)):
        return str(value)
    if isinstance(value, (set, frozenset, tuple)):
        return list(value)
    if isinstance(value, bytes):
        return value.hex()
    return str(value)


def _dump_json(value: Any) -> str:
    return json.dumps(
        value,
        default=_json_default,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _payload(model: Any, *, label: str) -> dict[str, Any]:
    """Convert a Pydantic-like object, mapping, dataclass, or namespace to a JSON mapping."""
    if hasattr(model, "model_dump"):
        value = model.model_dump(mode="json")
    elif isinstance(model, Mapping):
        value = dict(model)
    elif dataclasses.is_dataclass(model) and not isinstance(model, type):
        value = dataclasses.asdict(model)
    elif hasattr(model, "__dict__"):
        value = {key: item for key, item in vars(model).items() if not key.startswith("_")}
    else:
        raise TypeError(f"{label} must expose model_dump(mode='json') or mapping-like fields")
    if not isinstance(value, Mapping):
        raise TypeError(f"{label}.model_dump(mode='json') must return a mapping")
    # Round-tripping also validates that the fallback encoder can preserve every supplied field.
    return json.loads(_dump_json(dict(value)))


def _get(payload: Mapping[str, Any], *names: str, default: Any = None) -> Any:
    for name in names:
        if name in payload and payload[name] is not None:
            return payload[name]
    return default


def _text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (dict, list, tuple, set, frozenset)):
        return _dump_json(value)
    text = str(value).strip()
    return text or None


def _identifier(value: Any) -> str | None:
    text = _text(value)
    return text if text else None


def _canonical_url(value: Any) -> str:
    text = _text(value) or ""
    if not text:
        return ""
    try:
        parts = urlsplit(text)
    except ValueError:
        return text
    query = [
        (key, item)
        for key, item in parse_qsl(parts.query, keep_blank_values=True)
        if not key.casefold().startswith("utm_") and key.casefold() not in _TRACKING_QUERY_KEYS
    ]
    scheme = parts.scheme.casefold()
    hostname = (parts.hostname or "").casefold()
    try:
        port = parts.port
    except ValueError:
        port = None
    default_port = (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    if parts.username or parts.password:
        # Product URLs should not contain credentials, but retaining their original authority is
        # safer than attempting to reconstruct an unusual value incorrectly.
        authority = parts.netloc.casefold()
    else:
        authority = hostname
        if port is not None and not default_port:
            authority = f"{authority}:{port}"
    path = parts.path or ("/" if authority else "")
    return urlunsplit((scheme, authority, path, urlencode(sorted(query)), ""))


def _stable_id(prefix: str, *parts: Any) -> str:
    material = "\x1f".join((_text(part) or "").casefold() for part in parts)
    digest = hashlib.sha256(material.encode("utf-8")).hexdigest()
    return f"{prefix}_{digest[:32]}"


def _product_identity(
    product: Mapping[str, Any], raw: Mapping[str, Any], source: str, product_url: str
) -> str:
    maker = _get(product, "manufacturer", "brand")
    sku = _get(product, "sku")
    if sku:
        return "sku:" + (_text(maker) or "").casefold() + ":" + (_text(sku) or "").casefold()
    product_code = _get(product, "product_code", "productCode")
    if product_code:
        return "code:" + (_text(maker) or "").casefold() + ":" + (_text(product_code) or "").casefold()
    model = _get(product, "model")
    if model and maker:
        return "model:" + (_text(maker) or "").casefold() + ":" + (_text(model) or "").casefold()
    canonical_url = _canonical_url(product_url)
    if canonical_url:
        return "url:" + source.casefold() + ":" + canonical_url
    explicit = _identifier(_get(product, "product_id", "stable_id", "id"))
    if explicit:
        return "id:" + explicit.casefold()
    fingerprint = (
        _get(product, "name", "product_name", default=_get(raw, "product_name", "name")),
        _get(product, "brand", default=_get(raw, "brand")),
        _get(product, "manufacturer", default=_get(raw, "manufacturer")),
        _get(product, "category", default=_get(raw, "product_category", "category")),
        _get(product, "subcategory", default=_get(raw, "subcategory")),
        _get(product, "material", default=_get(raw, "material")),
        _get(product, "size_dimensions", "size", "dimensions", default=_get(raw, "size_dimensions")),
    )
    return "fingerprint:" + hashlib.sha256(_dump_json(fingerprint).encode()).hexdigest()


def _listing_identity(listing: Mapping[str, Any], source: str, product_url: str) -> str:
    canonical_url = _canonical_url(product_url)
    if canonical_url:
        return "url:" + source.casefold() + ":" + canonical_url
    explicit = _identifier(_get(listing, "listing_id", "stable_id", "id"))
    if explicit:
        return "id:" + explicit.casefold()
    return (
        "fingerprint:"
        + hashlib.sha256(
            _dump_json(
                (
                    source,
                    _get(listing, "product_id"),
                    _get(listing, "seller_name", "supplier_name", "seller"),
                    _get(listing, "unit_of_measurement", "unit"),
                )
            ).encode()
        ).hexdigest()
    )


class SQLiteRepository:
    """SQLite-backed product catalogue and append-only observation history.

    A repository owns one connection.  Its operations are protected by a re-entrant lock so Scrapy
    callbacks or importer threads may share the instance safely.  WAL and a busy timeout let readers
    inspect a live file-backed crawl without blocking the writer.
    """

    def __init__(
        self,
        database: str | Path,
        *,
        busy_timeout_ms: int = 5_000,
    ) -> None:
        if busy_timeout_ms < 0:
            raise ValueError("busy_timeout_ms must be non-negative")
        database_text = str(database)
        uri = database_text.startswith("file:")
        if database_text != ":memory:" and not uri:
            Path(database_text).expanduser().parent.mkdir(parents=True, exist_ok=True)
        self.database = database_text
        self._lock = threading.RLock()
        self._closed = False
        self._connection = sqlite3.connect(
            database_text,
            timeout=busy_timeout_ms / 1_000,
            isolation_level=None,
            check_same_thread=False,
            uri=uri,
        )
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._connection.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
        self._connection.execute("PRAGMA synchronous = NORMAL")
        self._connection.execute("PRAGMA journal_mode = WAL")
        self._fts_enabled = False
        self._create_schema()

    @property
    def connection(self) -> sqlite3.Connection:
        """Expose the connection for read-only diagnostics and database-native exports."""
        self._ensure_open()
        return self._connection

    def __enter__(self) -> SQLiteRepository:
        self._ensure_open()
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.close()

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._connection.close()
                self._closed = True

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("SQLiteRepository is closed")

    def _create_schema(self) -> None:
        schema = """
            CREATE TABLE IF NOT EXISTS scrape_runs (
                run_id TEXT PRIMARY KEY,
                source TEXT NOT NULL,
                status TEXT NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                raw_snapshot_count INTEGER NOT NULL DEFAULT 0,
                product_count INTEGER NOT NULL DEFAULT 0,
                listing_count INTEGER NOT NULL DEFAULT 0,
                metadata_json TEXT NOT NULL DEFAULT '{}',
                error TEXT
            );

            CREATE TABLE IF NOT EXISTS products (
                product_id TEXT PRIMARY KEY,
                identity_key TEXT NOT NULL UNIQUE,
                name TEXT,
                category TEXT,
                subcategory TEXT,
                brand TEXT,
                manufacturer TEXT,
                description TEXT,
                material TEXT,
                size_dimensions TEXT,
                model TEXT,
                sku TEXT,
                product_code TEXT,
                specifications_json TEXT,
                technical_specifications_json TEXT,
                manufacturer_details_json TEXT,
                images_json TEXT,
                additional_attributes_json TEXT,
                search_text TEXT NOT NULL DEFAULT '',
                payload_json TEXT NOT NULL,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS listings (
                listing_id TEXT PRIMARY KEY,
                identity_key TEXT NOT NULL UNIQUE,
                product_id TEXT NOT NULL REFERENCES products(product_id),
                source TEXT NOT NULL,
                product_url TEXT,
                canonical_url TEXT,
                seller_name TEXT,
                supplier_name TEXT,
                supplier_location TEXT,
                price_amount NUMERIC,
                discount_price_amount NUMERIC,
                currency TEXT,
                unit_of_measurement TEXT,
                minimum_order_quantity NUMERIC,
                minimum_order_unit TEXT,
                stock_status TEXT,
                availability_text TEXT,
                product_rating NUMERIC,
                number_of_reviews INTEGER,
                payload_json TEXT NOT NULL,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS raw_product_snapshots (
                snapshot_id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL REFERENCES scrape_runs(run_id) ON DELETE CASCADE,
                source TEXT NOT NULL,
                product_url TEXT,
                canonical_url TEXT,
                fetched_at TEXT NOT NULL,
                response_status INTEGER,
                body_sha256 TEXT,
                payload_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(run_id, source, canonical_url)
            );

            CREATE TABLE IF NOT EXISTS listing_observations (
                observation_id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL REFERENCES scrape_runs(run_id) ON DELETE CASCADE,
                snapshot_id TEXT NOT NULL REFERENCES raw_product_snapshots(snapshot_id) ON DELETE CASCADE,
                product_id TEXT NOT NULL REFERENCES products(product_id),
                listing_id TEXT NOT NULL REFERENCES listings(listing_id) ON DELETE CASCADE,
                source TEXT NOT NULL,
                observed_at TEXT NOT NULL,
                price_amount NUMERIC,
                discount_price_amount NUMERIC,
                currency TEXT,
                stock_status TEXT,
                availability_text TEXT,
                payload_json TEXT NOT NULL,
                UNIQUE(run_id, listing_id)
            );

            CREATE TABLE IF NOT EXISTS failed_urls (
                failure_id TEXT PRIMARY KEY,
                source TEXT NOT NULL,
                url TEXT NOT NULL,
                canonical_url TEXT NOT NULL,
                stage TEXT NOT NULL,
                error TEXT NOT NULL,
                status_code INTEGER,
                attempts INTEGER NOT NULL DEFAULT 1 CHECK (attempts >= 1),
                retryable INTEGER NOT NULL DEFAULT 1 CHECK (retryable IN (0, 1)),
                first_failed_at TEXT NOT NULL,
                last_failed_at TEXT NOT NULL,
                resolved_at TEXT,
                UNIQUE(source, canonical_url, stage)
            );

            CREATE INDEX IF NOT EXISTS idx_scrape_runs_source_started
                ON scrape_runs(source, started_at DESC);
            CREATE INDEX IF NOT EXISTS idx_products_name ON products(name COLLATE NOCASE);
            CREATE INDEX IF NOT EXISTS idx_products_category ON products(category, subcategory);
            CREATE INDEX IF NOT EXISTS idx_products_brand ON products(brand COLLATE NOCASE);
            CREATE INDEX IF NOT EXISTS idx_products_sku ON products(sku COLLATE NOCASE);
            CREATE INDEX IF NOT EXISTS idx_products_code ON products(product_code COLLATE NOCASE);
            CREATE INDEX IF NOT EXISTS idx_listings_product ON listings(product_id);
            CREATE INDEX IF NOT EXISTS idx_listings_source ON listings(source);
            CREATE INDEX IF NOT EXISTS idx_listings_source_url ON listings(source, canonical_url);
            CREATE INDEX IF NOT EXISTS idx_raw_snapshots_run ON raw_product_snapshots(run_id);
            CREATE INDEX IF NOT EXISTS idx_observations_run ON listing_observations(run_id);
            CREATE INDEX IF NOT EXISTS idx_observations_listing_time
                ON listing_observations(listing_id, observed_at DESC);
            CREATE INDEX IF NOT EXISTS idx_failures_pending
                ON failed_urls(source, resolved_at, retryable, last_failed_at);

            CREATE VIEW IF NOT EXISTS normalized_products AS SELECT * FROM products;
        """
        with self._lock:
            self._ensure_open()
            self._connection.executescript(schema)
            try:
                self._connection.executescript(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS products_fts USING fts5(
                        product_id UNINDEXED,
                        name,
                        category,
                        subcategory,
                        brand,
                        manufacturer,
                        description,
                        material,
                        model,
                        sku,
                        product_code
                    );
                    CREATE TRIGGER IF NOT EXISTS products_fts_insert AFTER INSERT ON products BEGIN
                        INSERT INTO products_fts(
                            product_id, name, category, subcategory, brand, manufacturer,
                            description, material, model, sku, product_code
                        ) VALUES (
                            new.product_id, new.name, new.category, new.subcategory, new.brand,
                            new.manufacturer, new.description, new.material, new.model, new.sku,
                            new.product_code
                        );
                    END;
                    CREATE TRIGGER IF NOT EXISTS products_fts_update AFTER UPDATE ON products BEGIN
                        DELETE FROM products_fts WHERE product_id = old.product_id;
                        INSERT INTO products_fts(
                            product_id, name, category, subcategory, brand, manufacturer,
                            description, material, model, sku, product_code
                        ) VALUES (
                            new.product_id, new.name, new.category, new.subcategory, new.brand,
                            new.manufacturer, new.description, new.material, new.model, new.sku,
                            new.product_code
                        );
                    END;
                    CREATE TRIGGER IF NOT EXISTS products_fts_delete AFTER DELETE ON products BEGIN
                        DELETE FROM products_fts WHERE product_id = old.product_id;
                    END;
                    """
                )
                self._fts_enabled = True
            except sqlite3.OperationalError:
                # SQLite can be compiled without FTS5. Indexed fields and LIKE search remain usable.
                self._fts_enabled = False

    def begin_run(
        self,
        source: str,
        *,
        run_id: str | None = None,
        metadata: Any | None = None,
        started_at: Any | None = None,
    ) -> str:
        source = source.strip()
        if not source:
            raise ValueError("source must not be empty")
        identifier = run_id or f"run_{uuid4().hex}"
        metadata_payload = {} if metadata is None else _payload(metadata, label="metadata")
        with self._lock:
            self._ensure_open()
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                self._connection.execute(
                    """
                    INSERT INTO scrape_runs(run_id, source, status, started_at, metadata_json)
                    VALUES (?, ?, 'running', ?, ?)
                    ON CONFLICT(run_id) DO NOTHING
                    """,
                    (identifier, source, _timestamp(started_at), _dump_json(metadata_payload)),
                )
                existing = self._connection.execute(
                    "SELECT source FROM scrape_runs WHERE run_id = ?", (identifier,)
                ).fetchone()
                if existing is None or existing["source"] != source:
                    raise ValueError(f"run_id {identifier!r} already belongs to another source")
                self._connection.commit()
            except BaseException:
                self._connection.rollback()
                raise
        return identifier

    def finish_run(
        self,
        run_id: str,
        status: str = "completed",
        *,
        error: str | None = None,
        metadata: Any | None = None,
        finished_at: Any | None = None,
    ) -> dict[str, Any]:
        status = status.strip()
        if not status:
            raise ValueError("status must not be empty")
        with self._lock:
            self._ensure_open()
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                current = self._connection.execute(
                    "SELECT metadata_json FROM scrape_runs WHERE run_id = ?", (run_id,)
                ).fetchone()
                if current is None:
                    raise KeyError(f"unknown scrape run: {run_id}")
                stored_metadata = json.loads(current["metadata_json"])
                if metadata is not None:
                    stored_metadata.update(_payload(metadata, label="metadata"))
                counts = self._connection.execute(
                    """
                    SELECT
                        (SELECT COUNT(*) FROM raw_product_snapshots WHERE run_id = ?) AS raw_count,
                        (SELECT COUNT(DISTINCT product_id) FROM listing_observations WHERE run_id = ?)
                            AS product_count,
                        (SELECT COUNT(DISTINCT listing_id) FROM listing_observations WHERE run_id = ?)
                            AS listing_count
                    """,
                    (run_id, run_id, run_id),
                ).fetchone()
                self._connection.execute(
                    """
                    UPDATE scrape_runs
                    SET status = ?, finished_at = COALESCE(finished_at, ?),
                        raw_snapshot_count = ?, product_count = ?, listing_count = ?,
                        metadata_json = ?, error = ?
                    WHERE run_id = ?
                    """,
                    (
                        status,
                        _timestamp(finished_at),
                        counts["raw_count"],
                        counts["product_count"],
                        counts["listing_count"],
                        _dump_json(stored_metadata),
                        error,
                        run_id,
                    ),
                )
                result = self._run_row(run_id)
                self._connection.commit()
            except BaseException:
                self._connection.rollback()
                raise
        return result

    def _run_row(self, run_id: str) -> dict[str, Any]:
        row = self._connection.execute("SELECT * FROM scrape_runs WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            raise KeyError(f"unknown scrape run: {run_id}")
        result = dict(row)
        result["metadata"] = json.loads(result.pop("metadata_json"))
        return result

    def get_run(self, run_id: str) -> dict[str, Any]:
        with self._lock:
            self._ensure_open()
            return self._run_row(run_id)

    def save_observation(
        self,
        raw: Any,
        product: Any,
        listing: Any,
        run_id: str,
    ) -> dict[str, str]:
        """Upsert one normalized product/listing and its raw, run-scoped observation atomically."""
        raw_data = _payload(raw, label="raw")
        product_data = _payload(product, label="product")
        listing_data = _payload(listing, label="listing")

        source = _text(_get(listing_data, "source", default=_get(raw_data, "source")))
        if not source:
            raise ValueError("raw or listing source is required")
        product_url = (
            _text(
                _get(
                    listing_data,
                    "product_url",
                    "product_page_url",
                    "url",
                    default=_get(raw_data, "product_page_url", "product_url", "url"),
                )
            )
            or ""
        )
        canonical_url = _canonical_url(product_url)
        observed_at = _timestamp(
            _get(listing_data, "observed_at", "fetched_at", default=_get(raw_data, "fetched_at"))
        )
        fetched_at = _timestamp(_get(raw_data, "fetched_at"), default=observed_at)

        product_identity = _product_identity(product_data, raw_data, source, product_url)
        requested_product_id = _identifier(_get(product_data, "product_id", "stable_id", "id")) or _stable_id(
            "prd", product_identity
        )
        listing_product_id = _identifier(_get(listing_data, "product_id"))
        if listing_product_id and listing_product_id != requested_product_id:
            raise ValueError("listing.product_id must match product.product_id")

        listing_identity = _listing_identity(listing_data, source, product_url)
        requested_listing_id = _identifier(_get(listing_data, "listing_id", "stable_id", "id")) or _stable_id(
            "lst", listing_identity
        )
        raw_identity = canonical_url or listing_identity
        snapshot_id = _stable_id("raw", run_id, source, raw_identity)

        with self._lock:
            self._ensure_open()
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                run = self._connection.execute(
                    "SELECT run_id FROM scrape_runs WHERE run_id = ?", (run_id,)
                ).fetchone()
                if run is None:
                    raise KeyError(f"unknown scrape run: {run_id}")

                existing_product = self._connection.execute(
                    "SELECT product_id FROM products WHERE identity_key = ?", (product_identity,)
                ).fetchone()
                product_id = (
                    existing_product["product_id"] if existing_product is not None else requested_product_id
                )
                self._upsert_product(
                    product_data,
                    product_id=product_id,
                    identity_key=product_identity,
                    seen_at=observed_at,
                )

                existing_listing = self._connection.execute(
                    "SELECT listing_id FROM listings WHERE identity_key = ?", (listing_identity,)
                ).fetchone()
                listing_id = (
                    existing_listing["listing_id"] if existing_listing is not None else requested_listing_id
                )
                self._upsert_listing(
                    listing_data,
                    listing_id=listing_id,
                    identity_key=listing_identity,
                    product_id=product_id,
                    source=source,
                    product_url=product_url,
                    canonical_url=canonical_url,
                    seen_at=observed_at,
                )

                body_sha256 = (
                    _text(_get(raw_data, "body_sha256"))
                    or hashlib.sha256(_dump_json(raw_data).encode("utf-8")).hexdigest()
                )
                self._connection.execute(
                    """
                    INSERT INTO raw_product_snapshots(
                        snapshot_id, run_id, source, product_url, canonical_url, fetched_at,
                        response_status, body_sha256, payload_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(snapshot_id) DO UPDATE SET
                        product_url = excluded.product_url,
                        fetched_at = excluded.fetched_at,
                        response_status = excluded.response_status,
                        body_sha256 = excluded.body_sha256,
                        payload_json = excluded.payload_json
                    """,
                    (
                        snapshot_id,
                        run_id,
                        source,
                        product_url or None,
                        canonical_url or raw_identity,
                        fetched_at,
                        _get(raw_data, "response_status", "status_code"),
                        body_sha256,
                        _dump_json(raw_data),
                        _utc_now(),
                    ),
                )

                observation_id = _stable_id("obs", run_id, listing_id)
                price = _get(listing_data, "price_amount", "price")
                discount_price = _get(listing_data, "discount_price_amount", "discount_price", "sale_price")
                self._connection.execute(
                    """
                    INSERT INTO listing_observations(
                        observation_id, run_id, snapshot_id, product_id, listing_id, source,
                        observed_at, price_amount, discount_price_amount, currency, stock_status,
                        availability_text, payload_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(run_id, listing_id) DO UPDATE SET
                        snapshot_id = excluded.snapshot_id,
                        product_id = excluded.product_id,
                        source = excluded.source,
                        observed_at = excluded.observed_at,
                        price_amount = excluded.price_amount,
                        discount_price_amount = excluded.discount_price_amount,
                        currency = excluded.currency,
                        stock_status = excluded.stock_status,
                        availability_text = excluded.availability_text,
                        payload_json = excluded.payload_json
                    """,
                    (
                        observation_id,
                        run_id,
                        snapshot_id,
                        product_id,
                        listing_id,
                        source,
                        observed_at,
                        price,
                        discount_price,
                        _text(_get(listing_data, "currency")),
                        _text(_get(listing_data, "stock_status", "availability")),
                        _text(_get(listing_data, "availability_text", "availability")),
                        _dump_json(listing_data),
                    ),
                )
                self._connection.commit()
            except BaseException:
                self._connection.rollback()
                raise

        return {
            "snapshot_id": snapshot_id,
            "product_id": product_id,
            "listing_id": listing_id,
            "observation_id": observation_id,
        }

    def _upsert_product(
        self,
        data: Mapping[str, Any],
        *,
        product_id: str,
        identity_key: str,
        seen_at: str,
    ) -> None:
        name = _text(_get(data, "name", "product_name"))
        category = _text(_get(data, "category", "product_category"))
        subcategory = _text(_get(data, "subcategory", "sub_category"))
        brand = _text(_get(data, "brand"))
        manufacturer = _text(_get(data, "manufacturer"))
        description = _text(_get(data, "description", "product_description"))
        material = _text(_get(data, "material"))
        dimensions = _text(_get(data, "size_dimensions", "size", "dimensions"))
        model = _text(_get(data, "model"))
        sku = _text(_get(data, "sku"))
        product_code = _text(_get(data, "product_code", "productCode"))
        search_text = " ".join(
            value
            for value in (
                name,
                category,
                subcategory,
                brand,
                manufacturer,
                description,
                material,
                dimensions,
                model,
                sku,
                product_code,
            )
            if value
        )
        self._connection.execute(
            """
            INSERT INTO products(
                product_id, identity_key, name, category, subcategory, brand, manufacturer,
                description, material, size_dimensions, model, sku, product_code,
                specifications_json, technical_specifications_json, manufacturer_details_json,
                images_json, additional_attributes_json, search_text, payload_json,
                first_seen_at, last_seen_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(product_id) DO UPDATE SET
                name = COALESCE(excluded.name, products.name),
                category = COALESCE(excluded.category, products.category),
                subcategory = COALESCE(excluded.subcategory, products.subcategory),
                brand = COALESCE(excluded.brand, products.brand),
                manufacturer = COALESCE(excluded.manufacturer, products.manufacturer),
                description = COALESCE(excluded.description, products.description),
                material = COALESCE(excluded.material, products.material),
                size_dimensions = COALESCE(excluded.size_dimensions, products.size_dimensions),
                model = COALESCE(excluded.model, products.model),
                sku = COALESCE(excluded.sku, products.sku),
                product_code = COALESCE(excluded.product_code, products.product_code),
                specifications_json = COALESCE(
                    excluded.specifications_json, products.specifications_json
                ),
                technical_specifications_json = COALESCE(
                    excluded.technical_specifications_json, products.technical_specifications_json
                ),
                manufacturer_details_json = COALESCE(
                    excluded.manufacturer_details_json, products.manufacturer_details_json
                ),
                images_json = COALESCE(excluded.images_json, products.images_json),
                additional_attributes_json = COALESCE(
                    excluded.additional_attributes_json, products.additional_attributes_json
                ),
                search_text = CASE
                    WHEN excluded.search_text <> '' THEN excluded.search_text ELSE products.search_text
                END,
                payload_json = excluded.payload_json,
                first_seen_at = MIN(products.first_seen_at, excluded.first_seen_at),
                last_seen_at = MAX(products.last_seen_at, excluded.last_seen_at)
            """,
            (
                product_id,
                identity_key,
                name,
                category,
                subcategory,
                brand,
                manufacturer,
                description,
                material,
                dimensions,
                model,
                sku,
                product_code,
                self._optional_json(_get(data, "specifications")),
                self._optional_json(_get(data, "technical_specifications")),
                self._optional_json(_get(data, "manufacturer_details")),
                self._optional_json(_get(data, "images", "product_images")),
                self._optional_json(_get(data, "additional_attributes")),
                search_text,
                _dump_json(data),
                seen_at,
                seen_at,
            ),
        )

    def _upsert_listing(
        self,
        data: Mapping[str, Any],
        *,
        listing_id: str,
        identity_key: str,
        product_id: str,
        source: str,
        product_url: str,
        canonical_url: str,
        seen_at: str,
    ) -> None:
        self._connection.execute(
            """
            INSERT INTO listings(
                listing_id, identity_key, product_id, source, product_url, canonical_url,
                seller_name, supplier_name, supplier_location, price_amount,
                discount_price_amount, currency, unit_of_measurement, minimum_order_quantity,
                minimum_order_unit, stock_status, availability_text, product_rating,
                number_of_reviews, payload_json, first_seen_at, last_seen_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(listing_id) DO UPDATE SET
                product_id = excluded.product_id,
                source = excluded.source,
                product_url = COALESCE(excluded.product_url, listings.product_url),
                canonical_url = COALESCE(excluded.canonical_url, listings.canonical_url),
                seller_name = COALESCE(excluded.seller_name, listings.seller_name),
                supplier_name = COALESCE(excluded.supplier_name, listings.supplier_name),
                supplier_location = COALESCE(
                    excluded.supplier_location, listings.supplier_location
                ),
                price_amount = COALESCE(excluded.price_amount, listings.price_amount),
                discount_price_amount = COALESCE(
                    excluded.discount_price_amount, listings.discount_price_amount
                ),
                currency = COALESCE(excluded.currency, listings.currency),
                unit_of_measurement = COALESCE(
                    excluded.unit_of_measurement, listings.unit_of_measurement
                ),
                minimum_order_quantity = COALESCE(
                    excluded.minimum_order_quantity, listings.minimum_order_quantity
                ),
                minimum_order_unit = COALESCE(
                    excluded.minimum_order_unit, listings.minimum_order_unit
                ),
                stock_status = COALESCE(excluded.stock_status, listings.stock_status),
                availability_text = COALESCE(
                    excluded.availability_text, listings.availability_text
                ),
                product_rating = COALESCE(excluded.product_rating, listings.product_rating),
                number_of_reviews = COALESCE(
                    excluded.number_of_reviews, listings.number_of_reviews
                ),
                payload_json = excluded.payload_json,
                first_seen_at = MIN(listings.first_seen_at, excluded.first_seen_at),
                last_seen_at = MAX(listings.last_seen_at, excluded.last_seen_at)
            """,
            (
                listing_id,
                identity_key,
                product_id,
                source,
                product_url or None,
                canonical_url or None,
                _text(_get(data, "seller_name", "seller")),
                _text(_get(data, "supplier_name", "supplier")),
                _text(_get(data, "supplier_location", "seller_location")),
                _get(data, "price_amount", "price"),
                _get(data, "discount_price_amount", "discount_price", "sale_price"),
                _text(_get(data, "currency")),
                _text(_get(data, "unit_of_measurement", "unit")),
                _get(data, "minimum_order_quantity", "minimum_order", "moq"),
                _text(_get(data, "minimum_order_unit")),
                _text(_get(data, "stock_status", "availability")),
                _text(_get(data, "availability_text", "availability")),
                _get(data, "product_rating", "rating"),
                _get(data, "number_of_reviews", "review_count", "reviews_count"),
                _dump_json(data),
                seen_at,
                seen_at,
            ),
        )

    @staticmethod
    def _optional_json(value: Any) -> str | None:
        return None if value is None else _dump_json(value)

    def record_failure(
        self,
        source: str,
        url: str,
        stage: str,
        error: str,
        status_code: int | None = None,
        attempts: int = 1,
        retryable: bool = True,
    ) -> str:
        if attempts < 1:
            raise ValueError("attempts must be at least 1")
        source, url, stage = source.strip(), url.strip(), stage.strip()
        if not source or not url or not stage:
            raise ValueError("source, url, and stage must not be empty")
        now = _utc_now()
        canonical_url = _canonical_url(url) or url
        failure_id = _stable_id("fail", source, canonical_url, stage)
        with self._lock:
            self._ensure_open()
            self._connection.execute(
                """
                INSERT INTO failed_urls(
                    failure_id, source, url, canonical_url, stage, error, status_code, attempts, retryable,
                    first_failed_at, last_failed_at, resolved_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                ON CONFLICT(source, canonical_url, stage) DO UPDATE SET
                    url = excluded.url,
                    error = excluded.error,
                    status_code = excluded.status_code,
                    attempts = failed_urls.attempts + excluded.attempts,
                    retryable = excluded.retryable,
                    last_failed_at = excluded.last_failed_at,
                    resolved_at = NULL
                """,
                (
                    failure_id,
                    source,
                    url,
                    canonical_url,
                    stage,
                    error,
                    status_code,
                    attempts,
                    int(retryable),
                    now,
                    now,
                ),
            )
        return failure_id

    def resolve_failure(self, source: str, url: str, stage: str | None = None) -> int:
        clauses = ["source = ?", "canonical_url = ?", "resolved_at IS NULL"]
        parameters: list[Any] = [source, _canonical_url(url) or url]
        if stage is not None:
            clauses.append("stage = ?")
            parameters.append(stage)
        parameters.extend((_utc_now(),))
        with self._lock:
            self._ensure_open()
            cursor = self._connection.execute(
                f"UPDATE failed_urls SET resolved_at = ? WHERE {' AND '.join(clauses)}",  # noqa: S608
                (parameters[-1], *parameters[:-1]),
            )
            return cursor.rowcount

    def pending_failures(
        self,
        source: str,
        *,
        retryable_only: bool = True,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        if limit is not None and limit < 1:
            raise ValueError("limit must be at least 1")
        clauses = ["source = ?", "resolved_at IS NULL"]
        parameters: list[Any] = [source]
        if retryable_only:
            clauses.append("retryable = 1")
        sql = f"""
            SELECT * FROM failed_urls
            WHERE {" AND ".join(clauses)}
            ORDER BY first_failed_at, failure_id
        """
        if limit is not None:
            sql += " LIMIT ?"
            parameters.append(limit)
        with self._lock:
            self._ensure_open()
            rows = self._connection.execute(sql, parameters).fetchall()
        results = [dict(row) for row in rows]
        for result in results:
            result["retryable"] = bool(result["retryable"])
        return results

    def product_count(self, source: str | None = None, *, run_id: str | None = None) -> int:
        clauses: list[str] = []
        parameters: list[Any] = []
        if source is not None:
            clauses.append("o.source = ?")
            parameters.append(source)
        if run_id is not None:
            clauses.append("o.run_id = ?")
            parameters.append(run_id)
        if clauses:
            sql = "SELECT COUNT(DISTINCT o.product_id) FROM listing_observations o WHERE " + " AND ".join(
                clauses
            )
        else:
            sql = "SELECT COUNT(*) FROM products"
        with self._lock:
            self._ensure_open()
            return int(self._connection.execute(sql, parameters).fetchone()[0])

    def listing_count(self, source: str | None = None, *, run_id: str | None = None) -> int:
        if run_id is not None:
            clauses = ["run_id = ?"]
            parameters: list[Any] = [run_id]
            if source is not None:
                clauses.append("source = ?")
                parameters.append(source)
            sql = "SELECT COUNT(DISTINCT listing_id) FROM listing_observations WHERE " + " AND ".join(clauses)
        elif source is not None:
            sql = "SELECT COUNT(*) FROM listings WHERE source = ?"
            parameters = [source]
        else:
            sql = "SELECT COUNT(*) FROM listings"
            parameters = []
        with self._lock:
            self._ensure_open()
            return int(self._connection.execute(sql, parameters).fetchone()[0])

    def count_products(self, source: str | None = None, *, run_id: str | None = None) -> int:
        return self.product_count(source, run_id=run_id)

    def count_listings(self, source: str | None = None, *, run_id: str | None = None) -> int:
        return self.listing_count(source, run_id=run_id)

    def counts(self, source: str | None = None, *, run_id: str | None = None) -> dict[str, int]:
        return {
            "products": self.product_count(source, run_id=run_id),
            "listings": self.listing_count(source, run_id=run_id),
        }

    def export_records(self, source: str | None = None) -> list[dict[str, Any]]:
        """Return one lossless nested export record per current source listing."""
        where = "WHERE l.source = ?" if source is not None else ""
        parameters = (source,) if source is not None else ()
        sql = f"""
            SELECT
                p.product_id,
                p.payload_json AS product_payload,
                p.first_seen_at AS product_first_seen_at,
                p.last_seen_at AS product_last_seen_at,
                l.listing_id,
                l.product_id AS listing_product_id,
                l.source AS listing_source,
                l.product_url,
                l.payload_json AS listing_payload,
                l.first_seen_at AS listing_first_seen_at,
                l.last_seen_at AS listing_last_seen_at,
                o.observation_id,
                o.run_id,
                o.observed_at,
                r.snapshot_id,
                r.payload_json AS raw_payload
            FROM listings l
            JOIN products p ON p.product_id = l.product_id
            LEFT JOIN listing_observations o ON o.observation_id = (
                SELECT newest.observation_id
                FROM listing_observations newest
                WHERE newest.listing_id = l.listing_id
                ORDER BY newest.observed_at DESC, newest.observation_id DESC
                LIMIT 1
            )
            LEFT JOIN raw_product_snapshots r ON r.snapshot_id = o.snapshot_id
            {where}
            ORDER BY p.product_id, l.source, l.listing_id
        """
        with self._lock:
            self._ensure_open()
            rows = self._connection.execute(sql, parameters).fetchall()
        records: list[dict[str, Any]] = []
        for row in rows:
            product = json.loads(row["product_payload"])
            product["product_id"] = row["product_id"]
            listing = json.loads(row["listing_payload"])
            listing.update(
                {
                    "listing_id": row["listing_id"],
                    "product_id": row["listing_product_id"],
                    "source": row["listing_source"],
                }
            )
            if row["product_url"] is not None:
                listing["product_url"] = row["product_url"]
            records.append(
                {
                    "raw": json.loads(row["raw_payload"]) if row["raw_payload"] else None,
                    "product": product,
                    "listing": listing,
                    "first_seen_at": row["product_first_seen_at"],
                    "last_seen_at": row["product_last_seen_at"],
                    "listing_first_seen_at": row["listing_first_seen_at"],
                    "listing_last_seen_at": row["listing_last_seen_at"],
                    "latest_run_id": row["run_id"],
                    "observed_at": row["observed_at"],
                    "snapshot_id": row["snapshot_id"],
                    "observation_id": row["observation_id"],
                }
            )
        return records

    def search_products(self, query: str, *, limit: int = 50) -> list[dict[str, Any]]:
        """Search indexed normalized product fields; FTS5 is used when SQLite provides it."""
        if limit < 1:
            raise ValueError("limit must be at least 1")
        terms = re.findall(r"[^\W_]+", query, flags=re.UNICODE)
        if not terms:
            return []
        parameters: tuple[Any, ...]
        if self._fts_enabled:
            match = " AND ".join(f'"{term.replace(chr(34), chr(34) * 2)}"' for term in terms)
            sql = """
                SELECT p.product_id, p.payload_json, p.first_seen_at, p.last_seen_at
                FROM products_fts f
                JOIN products p ON p.product_id = f.product_id
                WHERE products_fts MATCH ?
                ORDER BY bm25(products_fts), p.name
                LIMIT ?
            """
            parameters = (match, limit)
        else:
            patterns = [f"%{term.casefold()}%" for term in terms]
            sql = (
                "SELECT product_id, payload_json, first_seen_at, last_seen_at FROM products WHERE "
                + " AND ".join("LOWER(search_text) LIKE ?" for _ in patterns)
            )
            sql += " ORDER BY name LIMIT ?"
            parameters = (*patterns, limit)
        with self._lock:
            self._ensure_open()
            rows = self._connection.execute(sql, parameters).fetchall()
        return [
            {
                **json.loads(row["payload_json"]),
                "product_id": row["product_id"],
                "first_seen_at": row["first_seen_at"],
                "last_seen_at": row["last_seen_at"],
            }
            for row in rows
        ]


__all__ = ["SQLiteRepository"]
