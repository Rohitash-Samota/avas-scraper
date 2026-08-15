"""Command line entry point: ``avas-collect``."""

from __future__ import annotations

import argparse
import logging
import sys

from .config import get_settings
from .runner import run


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="avas-collect",
        description="Collect construction price observations into the AVAS review queue.")
    parser.add_argument("--dry-run", action="store_true",
                        help="print observations instead of posting them")
    parser.add_argument("--verbose", "-v", action="store_true", help="debug logging")
    arguments = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if arguments.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s")

    settings = get_settings()
    if arguments.dry_run:
        settings = settings.model_copy(update={"dry_run": True})

    try:
        result = run(settings)
    except Exception as error:  # noqa: BLE001 - surface a clean message to the operator
        logging.getLogger("avas_scraper").error("collection run failed: %s", error)
        return 1
    print(f"accepted={result.accepted_count} rejected={result.rejected_count}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
