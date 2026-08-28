"""Command line entry point: ``avas-catalog``."""

from __future__ import annotations

import argparse
import logging
import sys

from ..config import get_settings
from .runner import run
from .sites import available_sites


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="avas-catalog",
        description="Collect construction-material products into the AVAS catalogue.")
    parser.add_argument("--sites", nargs="*", metavar="SITE",
                        help=f"sites to crawl (known: {', '.join(available_sites())})")
    parser.add_argument("--dry-run", action="store_true",
                        help="crawl and write to disk, but post nothing to AVAS")
    parser.add_argument("--no-details", action="store_true",
                        help="collect only what listing pages carry, without following products")
    parser.add_argument("--max-products", type=int, metavar="N",
                        help="stop each site after N products")
    parser.add_argument("--list-sites", action="store_true", help="print the known sites and exit")
    parser.add_argument("--verbose", "-v", action="store_true", help="debug logging")
    arguments = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if arguments.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s")

    if arguments.list_sites:
        for site in available_sites():
            print(site)
        return 0

    settings = get_settings()
    overrides: dict[str, object] = {}
    if arguments.dry_run:
        overrides["dry_run"] = True
    if arguments.sites:
        overrides["catalog_sites"] = arguments.sites
    if arguments.no_details:
        overrides["catalog_follow_detail_pages"] = False
    if arguments.max_products is not None:
        overrides["catalog_max_products_per_site"] = arguments.max_products
    if overrides:
        settings = settings.model_copy(update=overrides)

    try:
        result = run(settings)
    except Exception as error:  # noqa: BLE001 - surface a clean message to the operator
        logging.getLogger("avas_scraper.catalog").error("catalogue run failed: %s", error)
        return 1
    print(f"created={result.created} updated={result.updated} rejected={result.rejected}")
    return 1 if result.failed_batches else 0


if __name__ == "__main__":
    sys.exit(main())
