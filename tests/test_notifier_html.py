from src.notifier import format_event_message


def test_event_message_escapes_untrusted_html_fields():
    message = format_event_message({
        "band_name": "<b>Fake band</b>",
        "date_local": "2027-05-01",
        "venue": "Hall <script>alert(1)</script>",
        "city": "Berlin & Hamburg",
        "country_code": "DE",
        "price_text": "<img src=x>",
        "source_type": "official <tag>",
        "ticket_url": "https://tickets.example/event?a=1&b=2",
    })

    assert "&lt;b&gt;Fake band&lt;/b&gt;" in message
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in message
    assert "Berlin &amp; Hamburg" in message
    assert "&lt;img src=x&gt;" in message
    assert "official &lt;tag&gt;" in message
    assert 'href="https://tickets.example/event?a=1&amp;b=2"' in message
    assert "<script>" not in message


def test_event_message_rejects_non_http_link_schemes():
    message = format_event_message({
        "band_name": "Test",
        "date_local": "2027-05-01",
        "city": "Berlin",
        "ticket_url": "javascript:alert(1)",
        "map_url": "data:text/html,hello",
    })

    assert "javascript:" not in message
    assert "data:text/html" not in message
    assert "<a href=" not in message
