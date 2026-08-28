"""Site-specific scrapers.

Each reads one site's pages and nothing else. Fetching, pacing, robots.txt, crawling, taxonomy
normalisation, de-duplication and submission are the shared pipeline, so a new site is normally a
:class:`~avas_scraper.catalog.site.SiteProfile` and no new code at all.
"""

from .generic import GenericStructuredAdapter
from .indiamart import IndiaMartCatalogAdapter
from .registry import PROFILES, adapter_for, available_sites

__all__ = [
    "GenericStructuredAdapter",
    "IndiaMartCatalogAdapter",
    "PROFILES",
    "adapter_for",
    "available_sites",
]
