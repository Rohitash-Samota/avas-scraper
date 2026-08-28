"""Compliant batch crawler for the AVAS construction-material catalogue.

The crawler is a standalone SQLite/search worker beside the platform-ingestion catalogue crawler.
Importing this package does not import Scrapy, so the lightweight collectors can run without the
optional ``product-db`` dependencies.
"""

from .config import SourceConfig, load_source_config

__all__ = ["SourceConfig", "load_source_config"]
