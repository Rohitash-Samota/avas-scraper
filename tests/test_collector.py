from datetime import date
from decimal import Decimal

import httpx
import pytest

from avas_scraper.client import AvasClient
from avas_scraper.config import Settings
from avas_scraper.fetcher import Fetcher, RobotsDisallowed
from avas_scraper.models import PriceObservation, parse_price, parse_unit
from avas_scraper.runner import sanitise
from avas_scraper.sources.google_cse import GoogleSearchSource
from avas_scraper.sources.indiamart import IndiaMartSource

LISTING_HTML = """
<html><body>
  <div class="card">
    <p class="prd-name">Red Clay Bricks</p>
    <p class="price">₹ 7,200 / 1000 Pieces</p>
    <div class="companyname">Jaipur Brick Traders</div>
    <div class="pdesc">Class A table moulded, 9x4x3 inch</div>
  </div>
  <div class="card">
    <p class="prd-name">Fly Ash Bricks</p>
    <p class="price">Rs 5,850 / 1000 Pieces</p>
    <div class="companyname">Rajasthan Blocks</div>
  </div>
  <div class="card">
    <p class="prd-name">Red Clay Bricks</p>
    <p class="price">₹ 7,200 / 1000 Pieces</p>
    <div class="companyname">Jaipur Brick Traders</div>
  </div>
  <div class="card">
    <p class="prd-name">Ask Price Bricks</p>
    <p class="price">Ask Price</p>
    <div class="companyname">No Rate Supplier</div>
  </div>
</body></html>
"""


# The layout the directory serves today, reduced to the parts the adapter reads. Kept alongside the
# older markup above because the selectors are ordered fallbacks and both have to keep working.
TEMPLATE7_HTML = """
<html><body><ul class="template7-products-grid">
  <li><article class="template7-product-card">
    <h2><a class="prdtitle template7-product-name" href="/p/1">Red Clay Bricks</a></h2>
    <div class="template7-card-meta"><div><span class="prc template7-product-price">&#8377; 7.80 </span>
      /<span class="prcut template7-product-price"> Piece</span></div></div>
    <dl class="template7-isq-list">
      <dt class="template7-isq-label">Brick Type</dt><dd class="template7-isq-value"> Red Clay Brick</dd>
      <dt class="template7-isq-label">Brick Class</dt><dd class="template7-isq-value"> First Class</dd>
    </dl>
    <a class="cncf1 template7-seller-name" href="/s/1">Jai Bhawani Entt Udyog</a>
  </article></li>
  <li><article class="template7-product-card">
    <h2><span class="prdtitle template7-product-name">Construction Red Clay Bricks</span></h2>
    <div class="template7-card-meta"><div><span class="prc template7-product-price">&#8377; 6.50 </span>
      /<span class="prcut template7-product-price"> Piece</span></div></div>
    <a class="cncf1 template7-seller-name" href="/s/2">R Narayan And Associates</a>
  </article></li>
  <li><article class="template7-product-card">
    <h2><span class="prdtitle template7-product-name">Bricks</span></h2>
    <div class="template7-card-meta"></div>
    <a class="cncf1 template7-seller-name" href="/s/3">Hari Om Tiles Industries</a>
  </article></li>
</ul></body></html>
"""


def settings(**overrides) -> Settings:
    base = {
        "api_base_url": "http://avas.test",
        "api_token": "test-token",
        "respect_robots": True,
        "request_delay_seconds": 0.0,
    }
    base.update(overrides)
    return Settings(**base)


class TestParsing:
    def test_reads_rupee_amounts_in_indian_grouping(self):
        assert parse_price("₹ 7,200 / 1000 Pieces") == Decimal("7200")
        assert parse_price("Rs 5,850") == Decimal("5850")
        assert parse_price("INR 410.50 per bag") == Decimal("410.50")

    def test_returns_nothing_for_listings_without_a_rate(self):
        assert parse_price("Ask Price") is None
        assert parse_price("") is None
        assert parse_price(None) is None

    def test_maps_supplier_phrasing_onto_avas_units(self):
        # "1000 Pieces" must not degrade to the per-piece unit, which would be 1000x wrong.
        assert parse_unit("₹ 7,200 / 1000 Pieces") == "1000_NOS"
        assert parse_unit("₹ 410 / Bag") == "BAG"
        assert parse_unit("₹ 62 / Cubic Feet") == "CFT"
        assert parse_unit("₹ 45 / Piece") == "NOS"

    def test_unknown_unit_falls_back_rather_than_guessing(self):
        assert parse_unit("₹ 900 / gunny sack", default="1000_NOS") == "1000_NOS"


class TestIndiaMartSource:
    def test_extracts_priced_listings_and_skips_the_rest(self):
        found = IndiaMartSource().parse(LISTING_HTML, date(2026, 8, 15))

        # Four cards: one duplicate collapsed, one "Ask Price" skipped.
        assert [item.item_name for item in found] == ["Red Clay Bricks", "Fly Ash Bricks"]
        assert found[0].unit_price == Decimal("7200")
        assert found[0].unit == "1000_NOS"
        assert found[0].supplier_name == "Jaipur Brick Traders"
        assert found[0].specification == "Class A table moulded, 9x4x3 inch"
        assert found[0].city == "Jaipur"
        assert found[0].category == "BRICK"

    def test_reads_the_current_directory_layout(self):
        found = IndiaMartSource().parse(TEMPLATE7_HTML, date(2026, 8, 15))

        # Three cards: the supplier quoting on request has no rate to read and is skipped.
        assert [item.item_name for item in found] == ["Red Clay Bricks", "Construction Red Clay Bricks"]
        assert found[0].unit_price == Decimal("7.80")
        # The unit lives in a sibling span; losing it would default to per-1000 and be 1000x wrong.
        assert found[0].unit == "NOS"
        assert found[0].supplier_name == "Jai Bhawani Entt Udyog"
        assert found[0].specification == "Brick Type: Red Clay Brick; Brick Class: First Class"
        # A card the site publishes without a spec list must not borrow the previous card's.
        assert found[1].specification is None

    def test_unrecognised_markup_yields_nothing_instead_of_wrong_prices(self):
        assert IndiaMartSource().parse("<html><body><div>redesigned</div></body></html>",
                                       date(2026, 8, 15)) == []


class TestGoogleSource:
    def test_reads_prices_from_official_api_results(self):
        source = GoogleSearchSource("key", "cse", "bricks price jaipur", "Jaipur", "BRICK")

        found = source.parse({"items": [
            {"title": "Red bricks in Jaipur", "snippet": "Rate ₹ 6,900 per 1000 pieces today",
             "link": "https://example.com/bricks", "displayLink": "example.com"},
            {"title": "Brick suppliers", "snippet": "Contact us for rates",
             "link": "https://example.com/contact"},
        ]}, date(2026, 8, 15))

        assert len(found) == 1
        assert found[0].unit_price == Decimal("6900")
        assert found[0].source_url == "https://example.com/bricks"
        assert found[0].source == "GOOGLE_PROGRAMMABLE_SEARCH"

    def test_empty_payload_is_not_an_error(self):
        source = GoogleSearchSource("key", "cse", "q", "Jaipur", "BRICK")
        assert source.parse({}, date(2026, 8, 15)) == []


class TestSanitise:
    def _observation(self, name: str, price: str, supplier: str = "S") -> PriceObservation:
        return PriceObservation(
            item_name=name, category="BRICK", city="Jaipur", unit="1000_NOS",
            unit_price=Decimal(price), observed_on=date(2026, 8, 15), supplier_name=supplier,
            source="TEST", source_url="https://example.com")

    def test_drops_implausible_and_duplicate_readings(self):
        given = [
            self._observation("Bricks", "7200"),
            self._observation("Bricks", "7200"),
            self._observation("Bricks", "0.10"),
            self._observation("Bricks", "99999999"),
        ]

        kept = sanitise(settings(), given)

        assert len(kept) == 1
        assert kept[0].unit_price == Decimal("7200")

    def test_honours_the_per_run_cap(self):
        given = [self._observation(f"Bricks {index}", "7200") for index in range(10)]

        assert len(sanitise(settings(max_observations_per_run=3), given)) == 3


class TestFetcher:
    def test_refuses_paths_disallowed_by_robots(self):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/robots.txt":
                return httpx.Response(200, text="User-agent: *\nDisallow: /jaipur/")
            return httpx.Response(200, text="<html></html>")

        transport = httpx.MockTransport(handler)
        with Fetcher(settings(), httpx.Client(transport=transport)) as fetcher:
            assert fetcher.allowed("https://dir.indiamart.com/jaipur/bricks.html") is False
            with pytest.raises(RobotsDisallowed):
                fetcher.get("https://dir.indiamart.com/jaipur/bricks.html")

    def test_missing_robots_file_is_treated_as_permissive(self):
        transport = httpx.MockTransport(
            lambda request: httpx.Response(404) if request.url.path == "/robots.txt"
            else httpx.Response(200, text="ok"))
        with Fetcher(settings(), httpx.Client(transport=transport)) as fetcher:
            assert fetcher.allowed("https://example.com/page") is True

    def test_retries_then_gives_up_on_persistent_server_errors(self):
        attempts = {"count": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/robots.txt":
                return httpx.Response(404)
            attempts["count"] += 1
            return httpx.Response(503)

        transport = httpx.MockTransport(handler)
        configured = settings(max_retries=3, retry_backoff_seconds=0.0)
        with Fetcher(configured, httpx.Client(transport=transport)) as fetcher:
            with pytest.raises(RuntimeError):
                fetcher.get("https://example.com/page")
        assert attempts["count"] == 3


class TestSubmission:
    def test_posts_on_the_scraper_channel_and_never_self_approves(self):
        captured: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            import json
            captured.append(json.loads(request.content))
            return httpx.Response(200, json={"id": "abc", "status": "PENDING"})

        observation = PriceObservation(
            item_name="Red Clay Bricks", category="BRICK", city="Jaipur", unit="1000_NOS",
            unit_price=Decimal("7200"), observed_on=date(2026, 8, 15),
            supplier_name="Jaipur Brick Traders", source="INDIAMART_DIRECTORY",
            source_url="https://dir.indiamart.com/jaipur/bricks.html")

        client = AvasClient(settings(), httpx.Client(
            transport=httpx.MockTransport(handler), base_url="http://avas.test"))
        result = client.submit_all([observation], "run-1")

        assert result.accepted_count == 1
        body = captured[0]
        assert body["sourceChannel"] == "SCRAPER"
        assert body["collectorRunId"] == "run-1"
        assert body["sourceUrl"] == "https://dir.indiamart.com/jaipur/bricks.html"
        # No field in the payload can approve the row; only an administrator decision can.
        assert "status" not in body

    def test_a_rejected_row_does_not_abort_the_remaining_batch(self):
        def handler(request: httpx.Request) -> httpx.Response:
            import json
            body = json.loads(request.content)
            if body["itemName"] == "Bad":
                return httpx.Response(400, json={"message": "unit is not recognised"})
            return httpx.Response(200, json={"id": "ok"})

        def build(name: str) -> PriceObservation:
            return PriceObservation(
                item_name=name, category="BRICK", city="Jaipur", unit="1000_NOS",
                unit_price=Decimal("7200"), observed_on=date(2026, 8, 15),
                source="TEST", source_url="https://example.com")

        client = AvasClient(settings(), httpx.Client(
            transport=httpx.MockTransport(handler), base_url="http://avas.test"))
        result = client.submit_all([build("Bad"), build("Good")], "run-2")

        assert result.accepted_count == 1
        assert result.rejected_count == 1
        assert "unit is not recognised" in result.rejected[0][1]

    def test_dry_run_never_touches_the_network(self):
        def handler(request: httpx.Request) -> httpx.Response:
            raise AssertionError("dry run must not post")

        observation = PriceObservation(
            item_name="Bricks", category="BRICK", city="Jaipur", unit="1000_NOS",
            unit_price=Decimal("7200"), observed_on=date(2026, 8, 15),
            source="TEST", source_url="https://example.com")

        client = AvasClient(settings(dry_run=True), httpx.Client(
            transport=httpx.MockTransport(handler), base_url="http://avas.test"))

        assert client.submit_all([observation], "run-3").accepted_count == 1

    def test_refuses_to_start_without_a_token_unless_previewing(self):
        with pytest.raises(ValueError, match="API_TOKEN"):
            AvasClient(settings(api_token=""))
