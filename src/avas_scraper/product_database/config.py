"""Validated, source-specific configuration for construction product crawls."""

from __future__ import annotations

import ipaddress
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ScraperModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ComplianceConfig(ScraperModel):
    """Human review that must happen before requests are sent to a source."""

    terms_reviewed: bool = False
    terms_url: str | None = None
    reviewed_at: str | None = None
    notes: str | None = None
    robots_obey: bool = True
    public_pages_only: bool = True

    @model_validator(mode="after")
    def access_controls_cannot_be_disabled(self) -> ComplianceConfig:
        if not self.robots_obey:
            raise ValueError("robots_obey must remain true")
        if not self.public_pages_only:
            raise ValueError("public_pages_only must remain true")
        return self


class FieldSelector(ScraperModel):
    """One Parsel query used to extract a product field.

    CSS is the default.  Prefix a query with ``xpath:`` when XPath is more precise.  CSS pseudo
    elements such as ``::text`` and ``::attr(content)`` are supported by Parsel.
    """

    query: str = Field(min_length=1)
    multiple: bool = False
    join_with: str = " "


class SpecificationSelector(ScraperModel):
    row: str
    name: str
    value: str
    target: str = Field(default="specifications", pattern=r"^(specifications|technical_specifications)$")


class SelectorConfig(ScraperModel):
    """Selectors unique to one source; link selectors select anchor elements, not href strings."""

    category_links: list[str] = Field(default_factory=list)
    product_links: list[str] = Field(default_factory=list)
    pagination_links: list[str] = Field(default_factory=list)
    breadcrumbs: list[str] = Field(default_factory=list)
    fields: dict[str, FieldSelector] = Field(default_factory=dict)
    specification_tables: list[SpecificationSelector] = Field(default_factory=list)

    @field_validator("fields", mode="before")
    @classmethod
    def expand_short_field_selectors(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        return {
            key: {"query": selector} if isinstance(selector, str) else selector
            for key, selector in value.items()
        }


class SourceConfig(ScraperModel):
    """All scope, extraction and politeness rules for a single public website."""

    source_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{1,62}$")
    display_name: str = Field(min_length=1, max_length=120)
    start_urls: list[str] = Field(min_length=1)
    allowed_domains: list[str] = Field(min_length=1)
    contact: str = Field(
        min_length=3,
        description="Public URL or email website operators can use to contact the crawler owner",
    )
    compliance: ComplianceConfig = Field(default_factory=ComplianceConfig)
    selectors: SelectorConfig
    default_currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    start_urls_are_construction_categories: bool = False
    category_probe_depth: int = Field(default=2, ge=0, le=10)
    include_terms: list[str] = Field(default_factory=list)
    exclude_terms: list[str] = Field(default_factory=list)
    keep_query_parameters: list[str] | None = None
    delay_seconds: float = Field(default=1.0, ge=0.25, le=120)
    timeout_seconds: float = Field(default=30.0, ge=1, le=300)
    retry_times: int = Field(default=3, ge=0, le=10)
    concurrent_requests_per_domain: int = Field(default=1, ge=1, le=8)
    max_response_bytes: int = Field(default=10_000_000, ge=100_000, le=100_000_000)
    max_pages: int | None = Field(default=None, ge=1)
    extra_request_headers: dict[str, str] = Field(default_factory=dict)

    @field_validator("allowed_domains")
    @classmethod
    def normalize_domains(cls, domains: list[str]) -> list[str]:
        result: list[str] = []
        for value in domains:
            domain = value.strip().rstrip(".").lower()
            if not domain or "://" in domain or "/" in domain or "@" in domain:
                raise ValueError(f"allowed domain must be a hostname: {value!r}")
            try:
                address = ipaddress.ip_address(domain.strip("[]"))
            except ValueError:
                address = None
            if address is not None:
                raise ValueError("IP-literal targets are not accepted; configure a public hostname")
            if domain not in result:
                result.append(domain)
        return result

    @field_validator("start_urls")
    @classmethod
    def validate_start_urls(cls, urls: list[str]) -> list[str]:
        for url in urls:
            parts = urlsplit(url)
            if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username:
                raise ValueError(f"start URL must be a public http(s) URL without credentials: {url}")
        return urls

    @field_validator("include_terms", "exclude_terms")
    @classmethod
    def validate_custom_terms(cls, terms: list[str]) -> list[str]:
        cleaned: list[str] = []
        for term in terms:
            value = re.sub(r"\s+", " ", term).strip().casefold()
            if len(value) < 2:
                raise ValueError("classification terms must contain at least two characters")
            if value not in cleaned:
                cleaned.append(value)
        return cleaned

    @field_validator("keep_query_parameters")
    @classmethod
    def normalize_query_allowlist(cls, names: list[str] | None) -> list[str] | None:
        if names is None:
            return None
        return sorted({name.strip() for name in names if name.strip()})

    @model_validator(mode="after")
    def start_urls_are_in_scope(self) -> SourceConfig:
        for url in self.start_urls:
            hostname = (urlsplit(url).hostname or "").lower()
            in_scope = any(
                hostname == domain or hostname.endswith(f".{domain}")
                for domain in self.allowed_domains
            )
            if not in_scope:
                raise ValueError(f"start URL hostname {hostname!r} is outside allowed_domains")
        if not self.selectors.product_links:
            raise ValueError("at least one product_links selector is required")
        return self

    @property
    def user_agent(self) -> str:
        return f"AVASConstructionCatalogBot/1.0 (+{self.contact})"

    def validate_for_crawl(self) -> None:
        if not self.compliance.terms_reviewed:
            raise ValueError(
                f"source {self.source_id!r} is disabled until its public-page terms are reviewed "
                "and compliance.terms_reviewed is set to true"
            )


def load_source_config(path: str | Path) -> SourceConfig:
    config_path = Path(path)
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON in source config {config_path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"source config {config_path} must contain a JSON object")
    return SourceConfig.model_validate(payload)
