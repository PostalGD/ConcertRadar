from src.sources.official_site import _discover_tour_page_urls


def test_discovery_finds_only_relevant_same_domain_tour_links():
    html = """
    <html><body>
      <a href="/tour">Tour dates</a>
      <a href="/live">Live shows</a>
      <a href="/about">About the band</a>
      <a href="https://tickets.example.net/band">Tickets</a>
      <a href="mailto:booking@example.com">Booking</a>
      <a href="/news/2027-tour-announcement">News</a>
    </body></html>
    """

    found = _discover_tour_page_urls(
        html,
        "https://band.example/",
        ["https://band.example/", "https://band.example/tour"],
        max_urls=5,
    )

    assert found == [
        "https://band.example/live",
        "https://band.example/news/2027-tour-announcement",
    ]


def test_discovery_respects_page_limit_and_deduplicates_query_variants():
    html = """
    <a href="/tour?lang=en">Tour EN</a>
    <a href="/tour?lang=ja">Tour JP</a>
    <a href="/shows">Shows</a>
    <a href="/events">Events</a>
    """

    found = _discover_tour_page_urls(
        html,
        "https://band.example/",
        ["https://band.example/"],
        max_urls=2,
    )

    assert len(found) == 2
    assert len(set(found)) == 2
    assert "https://band.example/tour" in found
