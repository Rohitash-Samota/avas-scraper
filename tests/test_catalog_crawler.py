"""The shared crawl pipeline, against fixture HTML so no test touches a live site."""

import dataclasses

import pytest

from avas_scraper.catalog.crawler import Crawler
from avas_scraper.catalog.site import CategoryPage, SiteProfile
from avas_scraper.catalog.sites.generic import GenericStructuredAdapter
from avas_scraper.catalog.sites.indiamart import IndiaMartCatalogAdapter
from avas_scraper.fetcher import RobotsDisallowed


class FakeResponse:
    def __init__(self, text: str) -> None:
        self.text = text


class FakeFetcher:
    """Serves fixture pages and records what was asked for.

    Adapters never reach the network themselves, so replacing the fetcher replaces every request a
    crawl makes - which is what lets the pipeline be tested without a site being involved.
    """

    def __init__(self, pages: dict[str, str], disallowed: set[str] | None = None,
                 broken: set[str] | None = None) -> None:
        self.pages = pages
        self.disallowed = disallowed or set()
        self.broken = broken or set()
        self.requested: list[str] = []

    def get(self, url: str, params=None):
        self.requested.append(url)
        if url in self.disallowed:
            raise RobotsDisallowed(f"robots.txt disallows {url}")
        if url in self.broken:
            raise RuntimeError("connection reset")
        if url not in self.pages:
            raise RuntimeError(f"404 {url}")
        return FakeResponse(self.pages[url])


PROFILE = SiteProfile(
    key="teststore",
    name="Test store",
    base_url="https://store.test",
    start_urls=("https://store.test/c/building",),
    terms_reviewed=True,
    terms_note="Fixture site.",
    category_link_selectors=("a.cat",),
    product_link_selectors=("a.product",),
    next_page_selectors=("a.next",),
    product_url_pattern=r"/p/",
    category_url_pattern=r"/c/",
    max_depth=2,
    max_pages_per_category=5,
    max_products=50,
    defaults={"city": "Jaipur", "state": "Rajasthan"},
)


def product_page(name: str, price: str = "395.00", sku: str = "SKU-1",
                 availability: str = "https://schema.org/InStock") -> str:
    return f"""
    <html><head>
      <script type="application/ld+json">{{
        "@context": "https://schema.org", "@type": "Product",
        "name": "{name}", "sku": "{sku}", "mpn": "MODEL-9",
        "description": "Ordinary Portland Cement, 53 grade, 50 kg bag.",
        "brand": {{"@type": "Brand", "name": "UltraTech"}},
        "manufacturer": {{"@type": "Organization", "name": "UltraTech Cement Ltd"}},
        "material": "Clinker and gypsum",
        "image": ["/img/cement-1.jpg", "https://cdn.store.test/cement-2.jpg"],
        "additionalProperty": [
          {{"@type": "PropertyValue", "name": "Grade", "value": "53"}},
          {{"@type": "PropertyValue", "name": "Size", "value": "50 kg"}},
          {{"@type": "PropertyValue", "name": "Minimum Order Quantity", "value": "20 Bags"}}
        ],
        "offers": {{"@type": "Offer", "price": "{price}", "priceCurrency": "INR",
                   "availability": "{availability}", "seller": {{"name": "Jaipur Cement Depot"}}}},
        "aggregateRating": {{"ratingValue": "4.4", "reviewCount": "212"}}
      }}</script>
      <script type="application/ld+json">{{"@type": "BreadcrumbList", "itemListElement":
        [{{"name": "Building Material"}}, {{"name": "Cement"}}]}}</script>
    </head><body><h1>{name}</h1></body></html>
    """


def test_a_structured_product_page_is_read_into_every_field_it_publishes():
    adapter = GenericStructuredAdapter(PROFILE)
    product = adapter.parse_product(product_page("UltraTech OPC 53 Cement"),
                                    "https://store.test/p/opc-53?utm_source=ads",
                                    CategoryPage("https://store.test/c/cement"))

    assert product is not None
    assert product.name == "UltraTech OPC 53 Cement"
    assert product.brand == "UltraTech"
    assert product.manufacturer == "UltraTech Cement Ltd"
    assert product.sku == "SKU-1"
    assert product.model_code == "MODEL-9"
    assert str(product.price) == "395.00"
    assert product.currency == "INR"
    assert product.availability == "https://schema.org/InStock"
    assert product.seller_name == "Jaipur Cement Depot"
    assert str(product.rating) == "4.4"
    assert product.review_count == 212
    assert product.size == "50 kg"
    assert product.material_composition == "Clinker and gypsum"
    assert product.specifications["Grade"] == "53"
    assert str(product.minimum_order_quantity) == "20"
    assert product.minimum_order_unit == "Bags"
    # The site's own breadcrumb, and the category derived from it.
    assert product.source_category_path == "Building Material > Cement"
    assert product.category == "CEMENT_CONCRETE"
    # Tracking parameters are out of the stored URL, and images are absolute.
    assert product.product_url == "https://store.test/p/opc-53"
    assert product.image_urls == ["https://store.test/img/cement-1.jpg",
                                  "https://cdn.store.test/cement-2.jpg"]
    # The verbatim reading travels with the row so a normalisation error stays recoverable.
    assert product.raw["jsonld"]["sku"] == "SKU-1"


def test_a_page_that_yields_only_a_name_is_skipped():
    # A row describing nothing a buyer could act on only makes the catalogue harder to search.
    adapter = GenericStructuredAdapter(PROFILE)
    thin = '<html><head><meta property="og:title" content="Cement"></head><body></body></html>'
    assert adapter.parse_product(thin, "https://store.test/p/thin", CategoryPage("x")) is None


def test_a_consumer_product_reached_by_accident_is_not_collected():
    adapter = GenericStructuredAdapter(PROFILE)
    page = product_page("Redmi Mobile Phone 5G")
    assert adapter.parse_product(page, "https://store.test/p/phone", CategoryPage("x")) is None


def test_a_struck_through_price_becomes_the_list_price_and_the_lower_one_the_discount():
    adapter = GenericStructuredAdapter(PROFILE)
    aggregate = ('"offers": {"@type": "AggregateOffer", "lowPrice": "380.00", '
                 '"highPrice": "420.00", "price": "380.00"')
    page = product_page("OPC 53 Cement").replace(
        '"offers": {"@type": "Offer", "price": "395.00"', aggregate)
    product = adapter.parse_product(page, "https://store.test/p/opc", CategoryPage("x"))
    assert str(product.price) == "420.00"
    assert str(product.discount_price) == "380.00"


def test_the_crawl_walks_categories_pagination_and_detail_pages():
    listing_one = """
    <html><body>
      <a class="cat" href="/c/cement">Cement</a>
      <a class="cat" href="/c/mobiles">Mobile Phones</a>
      <a class="product" href="/p/one">One</a>
      <a class="next" href="/c/building?page=2">Next</a>
    </body></html>"""
    listing_two = """
    <html><body><a class="product" href="/p/two">Two</a></body></html>"""
    cement_listing = """
    <html><body><a class="product" href="/p/three">Three</a></body></html>"""

    fetcher = FakeFetcher({
        "https://store.test/c/building": listing_one,
        "https://store.test/c/building?page=2": listing_two,
        "https://store.test/c/cement": cement_listing,
        "https://store.test/p/one": product_page("OPC 53 Cement", sku="A"),
        "https://store.test/p/two": product_page("PPC Cement", sku="B"),
        "https://store.test/p/three": product_page("White Cement", sku="C"),
    })
    result = Crawler(GenericStructuredAdapter(PROFILE), fetcher).crawl()

    assert sorted(product.name for product in result.products) == \
        ["OPC 53 Cement", "PPC Cement", "White Cement"]
    assert result.detail_pages_read == 3
    # The consumer-electronics category was recognised from its link text and never fetched.
    assert "https://store.test/c/mobiles" not in fetcher.requested
    assert result.skipped_non_construction >= 1


def test_pagination_stops_rather_than_looping_on_a_self_referential_next():
    # Several paginators render the last page's "next" as the current page. Following it is an
    # infinite crawl of one page.
    page = '<html><body><a class="product" href="/p/one">x</a>' \
           '<a class="next" href="/c/building">Next</a></body></html>'
    fetcher = FakeFetcher({
        "https://store.test/c/building": page,
        "https://store.test/p/one": product_page("OPC 53 Cement"),
    })
    result = Crawler(GenericStructuredAdapter(PROFILE), fetcher).crawl()
    assert result.listing_pages_read == 1
    assert len(result.products) == 1


def test_an_unreadable_url_is_recorded_and_the_crawl_continues():
    listing = """
    <html><body>
      <a class="product" href="/p/good">Good</a>
      <a class="product" href="/p/broken">Broken</a>
      <a class="product" href="/p/blocked">Blocked</a>
    </body></html>"""
    fetcher = FakeFetcher(
        pages={"https://store.test/c/building": listing,
               "https://store.test/p/good": product_page("OPC 53 Cement")},
        disallowed={"https://store.test/p/blocked"},
        broken={"https://store.test/p/broken"})
    result = Crawler(GenericStructuredAdapter(PROFILE), fetcher).crawl()

    assert len(result.products) == 1
    assert {failure.url for failure in result.failures} == {
        "https://store.test/p/broken", "https://store.test/p/blocked"}
    assert any("robots.txt" in failure.reason for failure in result.failures)


def test_a_site_whose_terms_have_not_been_reviewed_is_refused_not_warned_about():
    # robots.txt governs what may be fetched. It does not say that collecting a catalogue is
    # permitted, and a warning in a log is not a decision anyone made.
    profile = dataclasses.replace(PROFILE, terms_reviewed=False)
    with pytest.raises(PermissionError, match="terms_reviewed"):
        Crawler(GenericStructuredAdapter(profile), FakeFetcher({})).crawl()


def test_the_crawl_stays_on_the_site_it_was_pointed_at():
    listing = """
    <html><body>
      <a class="cat" href="https://other.test/c/cement">Elsewhere</a>
      <a class="product" href="https://other.test/p/x">Elsewhere</a>
      <a class="product" href="/p/one">Here</a>
    </body></html>"""
    fetcher = FakeFetcher({
        "https://store.test/c/building": listing,
        "https://store.test/p/one": product_page("OPC 53 Cement"),
    })
    Crawler(GenericStructuredAdapter(PROFILE), fetcher).crawl()
    assert not any("other.test" in url for url in fetcher.requested)


# --- IndiaMART, whose cards already carry the product -----------------------------------------

INDIAMART_LISTING = """
<html><body><ul class="template7-products-grid">
  <li><article class="template7-product-card">
    <h2><a class="cardlinks template7-product-name"
           href="/proddetail/red-clay-bricks-1.html">Red Clay Bricks</a></h2>
    <div class="template7-card-meta"><div><span class="prc">&#8377; 7.80 </span>
      /<span class="prcut"> Piece</span></div></div>
    <dl class="template7-isq-list">
      <dt class="template7-isq-label">Brick Type</dt><dd class="template7-isq-value"> Red Clay Brick</dd>
      <dt class="template7-isq-label">Brick Size</dt><dd class="template7-isq-value"> 9x4x3 inch</dd>
    </dl>
    <a class="cncf1 template7-seller-name" href="/s/1">Jai Bhawani Entt Udyog</a>
    <span class="template7-seller-location">Jaipur, Rajasthan</span>
    <img class="productImg" data-src="/img/brick.jpg" src="data:image/gif;base64,AA">
  </article></li>
  <li><article class="template7-product-card">
    <h2><a class="cardlinks template7-product-name"
           href="/proddetail/ask-price-2.html">Fly Ash Bricks</a></h2>
    <div class="template7-card-meta"><div><span class="prc">Ask Price</span></div></div>
    <a class="cncf1 template7-seller-name" href="/s/2">Rajasthan Blocks</a>
  </article></li>
</ul></body></html>
"""

INDIAMART_PROFILE = SiteProfile(
    key="indiamart",
    name="IndiaMART",
    base_url="https://dir.indiamart.com",
    start_urls=("https://dir.indiamart.com/jaipur/bricks.html",),
    terms_reviewed=True,
    terms_note="Fixture.",
    product_url_pattern=r"/proddetail/",
    category_url_pattern=r"dir\.indiamart\.com/",
    max_depth=0,
    max_pages_per_category=1,
    max_products=50,
    defaults={"city": "Jaipur", "state": "Rajasthan"},
)


def test_indiamart_products_are_read_from_the_listing_card_itself():
    adapter = IndiaMartCatalogAdapter(INDIAMART_PROFILE)
    page = CategoryPage("https://dir.indiamart.com/jaipur/bricks.html", ("Bricks",))
    products = adapter.listing_products(INDIAMART_LISTING, page)

    assert len(products) == 2
    brick = products[0]
    assert brick.name == "Red Clay Bricks"
    assert str(brick.price) == "7.80"
    assert brick.unit == "Piece"
    assert brick.seller_name == "Jai Bhawani Entt Udyog"
    assert brick.seller_location == "Jaipur, Rajasthan"
    assert brick.seller_city == "Jaipur"
    assert brick.category == "MASONRY"
    # The label/value block is rejoined explicitly: read as one string the site's own markup
    # runs each label into its value ("Brick Size9x4x3 inch").
    assert brick.specifications["Brick Size"] == "9x4x3 inch"
    # Lazy-loaded images live in a data attribute; src is a spacer.
    assert brick.image_urls == ["https://dir.indiamart.com/img/brick.jpg"]


def test_only_a_card_that_gave_no_rate_costs_a_detail_request():
    # For a directory of forty products, reading the cards is one request rather than forty-one.
    fetcher = FakeFetcher({
        "https://dir.indiamart.com/jaipur/bricks.html": INDIAMART_LISTING,
        "https://dir.indiamart.com/proddetail/ask-price-2.html":
            product_page("Fly Ash Bricks", price="6.50", sku="FAB-1"),
    })
    result = Crawler(IndiaMartCatalogAdapter(INDIAMART_PROFILE), fetcher).crawl()

    assert "https://dir.indiamart.com/proddetail/red-clay-bricks-1.html" not in fetcher.requested
    assert "https://dir.indiamart.com/proddetail/ask-price-2.html" in fetcher.requested
    assert result.detail_pages_read == 1


def test_the_detail_pages_fuller_reading_replaces_the_card_it_came_from():
    # The card and the detail page describe one product. Keeping whichever says more is what makes
    # the card shortcut safe.
    fetcher = FakeFetcher({
        "https://dir.indiamart.com/jaipur/bricks.html": INDIAMART_LISTING,
        "https://dir.indiamart.com/proddetail/ask-price-2.html":
            product_page("Fly Ash Bricks", price="6.50", sku="FAB-1"),
    })
    result = Crawler(IndiaMartCatalogAdapter(INDIAMART_PROFILE), fetcher).crawl()

    by_name = {product.name: product for product in result.products}
    assert len(result.products) == 2
    assert str(by_name["Fly Ash Bricks"].price) == "6.50"
    assert by_name["Fly Ash Bricks"].sku == "FAB-1"
    assert result.duplicates_dropped == 1
