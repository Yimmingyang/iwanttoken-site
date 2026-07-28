from __future__ import annotations

import socket

import pytest
import requests

from brave_search import (
    BraveAuthenticationError,
    BraveRateLimitError,
    BraveSearchClient,
    BraveSearchTimeout,
)
from lead_discovery import (
    ContentTooLargeError,
    DisallowedContentError,
    PublicEvidenceCollector,
    RobotsDeniedError,
    UnsafeUrlError,
)


class FakeResponse:
    def __init__(
        self,
        *,
        status_code=200,
        json_data=None,
        headers=None,
        body=b"",
        url="https://example.com/",
    ):
        self.status_code = status_code
        self._json_data = json_data
        self.headers = headers or {}
        self.body = body
        self.url = url
        self.text = body.decode("utf-8", errors="replace")

    def json(self):
        if isinstance(self._json_data, Exception):
            raise self._json_data
        return self._json_data

    def iter_content(self, chunk_size=65536):
        for offset in range(0, len(self.body), chunk_size):
            yield self.body[offset : offset + chunk_size]


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if not self.responses:
            raise AssertionError(f"Unexpected request: {method} {url}")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def get(self, url, **kwargs):
        return self.request("GET", url, **kwargs)


class FakeResolver:
    def __init__(self, *, addresses=None, mx_domains=None):
        self.addresses = addresses or {"example.com": ["93.184.216.34"]}
        self.mx_domains = (
            {"example.com"} if mx_domains is None else set(mx_domains)
        )
        self.calls = []

    def resolve(self, host, record_type):
        self.calls.append((host, record_type))
        if record_type in {"A", "AAAA"}:
            values = self.addresses.get(host)
            if values is None:
                raise socket.gaierror(host)
            return values
        if record_type == "MX":
            if host not in self.mx_domains:
                raise RuntimeError("no MX")
            return [f"10 mail.{host}."]
        raise AssertionError(record_type)


def html_response(html, *, url="https://example.com/"):
    return FakeResponse(
        headers={"Content-Type": "text/html; charset=utf-8"},
        body=html.encode("utf-8"),
        url=url,
    )


def robots_response(body="User-agent: *\nAllow: /"):
    return FakeResponse(
        headers={"Content-Type": "text/plain"},
        body=body.encode("utf-8"),
        url="https://example.com/robots.txt",
    )


def test_brave_search_success_uses_required_endpoint_headers_and_parameters():
    session = FakeSession(
        [
            FakeResponse(
                json_data={
                    "web": {
                        "results": [
                            {
                                "title": "Acme AI",
                                "url": "https://example.com/",
                                "description": "AI automation agency",
                            }
                        ]
                    }
                }
            )
        ]
    )
    client = BraveSearchClient(api_key="test-key", session=session)

    results = client.search('"AI automation agency" "OpenAI" clients', country="us")

    assert results == [
        {
            "title": "Acme AI",
            "url": "https://example.com/",
            "description": "AI automation agency",
        }
    ]
    method, url, kwargs = session.calls[0]
    assert method == "GET"
    assert url == "https://api.search.brave.com/res/v1/web/search"
    assert kwargs["headers"]["X-Subscription-Token"] == "test-key"
    assert kwargs["params"] == {
        "q": '"AI automation agency" "OpenAI" clients',
        "count": 20,
        "search_lang": "en",
        "safesearch": "strict",
        "country": "us",
    }
    assert kwargs["timeout"] == 10


@pytest.mark.parametrize(
    ("response", "error_type"),
    [
        (FakeResponse(status_code=401, json_data={}), BraveAuthenticationError),
        (FakeResponse(status_code=429, json_data={}), BraveRateLimitError),
        (requests.Timeout("slow"), BraveSearchTimeout),
    ],
)
def test_brave_search_maps_auth_rate_limit_and_timeout(response, error_type):
    client = BraveSearchClient(api_key="test-key", session=FakeSession([response]))

    with pytest.raises(error_type):
        client.search("query", country="ca")


def test_brave_search_returns_empty_list_for_empty_results():
    client = BraveSearchClient(
        api_key="test-key",
        session=FakeSession([FakeResponse(json_data={"web": {"results": []}})]),
    )

    assert client.search("query", country="gb") == []


def test_brave_search_reads_key_only_from_environment(monkeypatch):
    monkeypatch.delenv("BRAVE_SEARCH_API_KEY", raising=False)
    with pytest.raises(ValueError, match="BRAVE_SEARCH_API_KEY"):
        BraveSearchClient.from_env(session=FakeSession([]))

    monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "environment-key")
    client = BraveSearchClient.from_env(session=FakeSession([]))
    assert client.api_key == "environment-key"


def test_search_many_limits_each_daily_run_to_five_queries():
    session = FakeSession(
        [FakeResponse(json_data={"web": {"results": []}}) for _ in range(5)]
    )
    client = BraveSearchClient(api_key="test-key", session=session)

    client.search_many([f"query-{index}" for index in range(8)], country="au")

    assert len(session.calls) == 5


def test_public_fetch_honors_robots_deny():
    collector = PublicEvidenceCollector(
        session=FakeSession(
            [robots_response("User-agent: *\nDisallow: /private")]
        ),
        resolver=FakeResolver(),
    )

    with pytest.raises(RobotsDeniedError):
        collector.fetch_page("https://example.com/private")


def test_public_fetch_rejects_http_login_and_private_or_reserved_hosts():
    resolver = FakeResolver(
        addresses={
            "private.example": ["10.0.0.8"],
            "reserved.example": ["192.0.2.10"],
            "loopback.example": ["127.0.0.1"],
        }
    )
    collector = PublicEvidenceCollector(session=FakeSession([]), resolver=resolver)

    unsafe_urls = [
        "http://example.com/",
        "https://example.com/login",
        "https://private.example/",
        "https://reserved.example/",
        "https://loopback.example/",
    ]
    for url in unsafe_urls:
        with pytest.raises(UnsafeUrlError):
            collector.fetch_page(url)


def test_public_fetch_rechecks_dns_for_redirect_and_blocks_private_destination():
    session = FakeSession(
        [
            robots_response(),
            FakeResponse(
                status_code=302,
                headers={"Location": "https://internal.example/secret"},
            ),
        ]
    )
    resolver = FakeResolver(
        addresses={
            "example.com": ["93.184.216.34"],
            "internal.example": ["172.16.0.5"],
        }
    )
    collector = PublicEvidenceCollector(session=session, resolver=resolver)

    with pytest.raises(UnsafeUrlError):
        collector.fetch_page("https://example.com/")

    assert ("internal.example", "A") in resolver.calls


def test_public_fetch_rejects_non_html_oversized_and_timeout_responses():
    non_html = PublicEvidenceCollector(
        session=FakeSession(
            [
                robots_response(),
                FakeResponse(
                    headers={"Content-Type": "application/pdf"},
                    body=b"%PDF",
                ),
            ]
        ),
        resolver=FakeResolver(),
    )
    with pytest.raises(DisallowedContentError):
        non_html.fetch_page("https://example.com/")

    oversized = PublicEvidenceCollector(
        session=FakeSession(
            [
                robots_response(),
                FakeResponse(
                    headers={
                        "Content-Type": "text/html",
                        "Content-Length": str(1024 * 1024 + 1),
                    },
                ),
            ]
        ),
        resolver=FakeResolver(),
    )
    with pytest.raises(ContentTooLargeError):
        oversized.fetch_page("https://example.com/")

    timed_out = PublicEvidenceCollector(
        session=FakeSession([robots_response(), requests.Timeout("slow")]),
        resolver=FakeResolver(),
    )
    with pytest.raises(TimeoutError):
        timed_out.fetch_page("https://example.com/")


def test_public_fetch_stops_stream_after_one_mebibyte():
    oversized_body = b"<" + (b"a" * (1024 * 1024 + 1))
    collector = PublicEvidenceCollector(
        session=FakeSession(
            [
                robots_response(),
                FakeResponse(
                    headers={"Content-Type": "text/html"},
                    body=oversized_body,
                ),
            ]
        ),
        resolver=FakeResolver(),
    )

    with pytest.raises(ContentTooLargeError):
        collector.fetch_page("https://example.com/")


def test_discovery_fetches_at_most_three_public_pages_on_the_same_domain():
    home = """
    <html><head><title>Acme AI</title></head><body>
      <a href="/services">Services</a>
      <a href="/contact">Contact</a>
      <a href="/products">Products</a>
      <a href="https://other.example/about">External</a>
    </body></html>
    """
    session = FakeSession(
        [
            robots_response(),
            html_response(home),
            html_response("<html><body>OpenAI integration services</body></html>"),
            html_response(
                '<html><body><a href="mailto:hello@example.com">Email us</a></body></html>'
            ),
        ]
    )
    collector = PublicEvidenceCollector(
        session=session,
        resolver=FakeResolver(mx_domains={"example.com"}),
    )

    collector.collect("https://example.com/", country="us")

    requested_pages = [
        url
        for _, url, _ in session.calls
        if not url.endswith("/robots.txt")
    ]
    assert requested_pages == [
        "https://example.com/",
        "https://example.com/services",
        "https://example.com/contact",
    ]


def test_visible_same_domain_mailto_is_accepted_with_source_and_mx_timestamp():
    html = """
    <html><head><meta property="og:site_name" content="Acme AI"></head>
    <body>
      <h1>AI automation for client teams</h1>
      <p>We build OpenAI integrations, LLM applications, and AI agents.</p>
      <a href="mailto:founder@example.com">Contact our founder</a>
      <time datetime="2026-07-20">Updated</time>
    </body></html>
    """
    collector = PublicEvidenceCollector(
        session=FakeSession([robots_response(), html_response(html)]),
        resolver=FakeResolver(mx_domains={"example.com"}),
        now=lambda: "2026-07-28T12:00:00+00:00",
    )

    evidence = collector.collect("https://example.com/", country="us")

    assert evidence["company_name"] == "Acme AI"
    assert evidence["domain"] == "example.com"
    assert evidence["country"] == "us"
    assert evidence["contact_name"] == "Founder"
    assert evidence["contact_email"] == "founder@example.com"
    assert evidence["contact_source_url"] == "https://example.com/"
    assert evidence["mx_verified_at"] == "2026-07-28T12:00:00+00:00"
    assert evidence["last_updated_signal"] == "2026-07-20"
    assert "ai automation" in evidence["segment_signals"]
    assert evidence["service_evidence"]


@pytest.mark.parametrize(
    "email",
    [
        "person@gmail.com",
        "person@yahoo.com",
        "person@outlook.com",
        "support@example.com",
        "privacy@example.com",
        "abuse@example.com",
        "billing@example.com",
        "careers@example.com",
        "legal@example.com",
        "hello@other-company.com",
    ],
)
def test_personal_disallowed_role_and_cross_domain_addresses_are_rejected(email):
    html = f'<html><body><a href="mailto:{email}">Contact</a></body></html>'
    collector = PublicEvidenceCollector(
        session=FakeSession([robots_response(), html_response(html)]),
        resolver=FakeResolver(
            mx_domains={"example.com", email.rsplit("@", 1)[-1]}
        ),
    )

    evidence = collector.collect("https://example.com/", country="ca")

    assert evidence["contact_email"] == ""
    assert evidence["contact_source_url"] == ""
    assert evidence["mx_verified_at"] == ""


def test_same_domain_address_without_mx_is_rejected():
    html = '<html><body><a href="mailto:hello@example.com">Email us</a></body></html>'
    collector = PublicEvidenceCollector(
        session=FakeSession([robots_response(), html_response(html)]),
        resolver=FakeResolver(mx_domains=set()),
    )

    evidence = collector.collect("https://example.com/", country="gb")

    assert evidence["contact_email"] == ""
    assert ("example.com", "MX") in collector.resolver.calls


def test_anti_solicitation_language_is_reported():
    html = """
    <html><body>
      <p>Please do not send unsolicited sales emails to addresses on this site.</p>
    </body></html>
    """
    collector = PublicEvidenceCollector(
        session=FakeSession([robots_response(), html_response(html)]),
        resolver=FakeResolver(),
    )

    evidence = collector.collect("https://example.com/", country="ca")

    assert evidence["anti_solicitation_found"] is True
