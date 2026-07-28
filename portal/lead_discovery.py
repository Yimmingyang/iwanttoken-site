from __future__ import annotations

import ipaddress
import re
import socket
from datetime import datetime, timezone
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import dns.resolver
import requests
from bs4 import BeautifulSoup


USER_AGENT = "iwanttoken-research/1.0 (+https://iwanttoken.online)"
MAX_RESPONSE_BYTES = 1024 * 1024
MAX_PAGES_PER_DOMAIN = 3
MAX_REDIRECTS = 5

PERSONAL_EMAIL_DOMAINS = frozenset(
    {
        "gmail.com",
        "googlemail.com",
        "yahoo.com",
        "yahoo.co.uk",
        "outlook.com",
        "hotmail.com",
        "live.com",
        "icloud.com",
        "aol.com",
        "proton.me",
        "protonmail.com",
    }
)
DISALLOWED_ROLE_LOCALPARTS = frozenset(
    {
        "abuse",
        "billing",
        "careers",
        "career",
        "compliance",
        "jobs",
        "legal",
        "privacy",
        "security",
        "support",
    }
)
PREFERRED_LOCALPARTS = (
    "founder",
    "ceo",
    "cto",
    "partnerships",
    "partners",
    "hello",
    "contact",
    "info",
)
SEGMENT_PHRASES = (
    "ai automation",
    "openai integration",
    "chatbot development",
    "llm application",
    "generative ai",
    "ai agent",
    "software development",
)
ANTI_SOLICITATION_PHRASES = (
    "do not send unsolicited",
    "no unsolicited email",
    "no sales emails",
    "no solicitations",
    "do not contact us for sales",
)
SERVICE_LINK_TERMS = ("service", "solution", "product", "work", "expertise")
CONTACT_LINK_TERMS = ("contact", "about", "team")
LOGIN_PATH_TERMS = (
    "/login",
    "/signin",
    "/sign-in",
    "/auth",
    "/account",
    "/portal",
    "/dashboard",
)


class LeadDiscoveryError(RuntimeError):
    pass


class UnsafeUrlError(LeadDiscoveryError):
    pass


class RobotsDeniedError(LeadDiscoveryError):
    pass


class DisallowedContentError(LeadDiscoveryError):
    pass


class ContentTooLargeError(LeadDiscoveryError):
    pass


class SystemResolver:
    def resolve(self, host, record_type):
        if record_type == "MX":
            return dns.resolver.resolve(host, "MX")
        family = socket.AF_INET if record_type == "A" else socket.AF_INET6
        return {
            item[4][0]
            for item in socket.getaddrinfo(host, 443, family, socket.SOCK_STREAM)
        }


class PublicEvidenceCollector:
    def __init__(self, *, session=None, resolver=None, now=None):
        self.session = session or requests.Session()
        self.resolver = resolver or SystemResolver()
        self.now = now or (
            lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
        )
        self._robots_cache = {}
        self._page_counts = {}

    def fetch_page(self, url):
        normalized_url = self._validate_url(url)
        domain = _company_domain(urlsplit(normalized_url).hostname)
        if self._page_counts.get(domain, 0) >= MAX_PAGES_PER_DOMAIN:
            raise LeadDiscoveryError("maximum pages per domain reached")
        if not self._robots_allows(normalized_url):
            raise RobotsDeniedError(f"robots.txt disallows {normalized_url}")

        response = self._get_with_safe_redirects(normalized_url)
        if not 200 <= response.status_code < 300:
            raise LeadDiscoveryError(f"public page returned HTTP {response.status_code}")
        content_type = response.headers.get("Content-Type", "").casefold()
        if "text/html" not in content_type:
            raise DisallowedContentError("only HTML pages may be collected")
        content_length = _integer_header(response.headers.get("Content-Length"))
        if content_length is not None and content_length > MAX_RESPONSE_BYTES:
            raise ContentTooLargeError("page exceeds 1 MiB")

        body = bytearray()
        for chunk in response.iter_content(chunk_size=65536):
            if not chunk:
                continue
            body.extend(chunk)
            if len(body) > MAX_RESPONSE_BYTES:
                raise ContentTooLargeError("page exceeds 1 MiB")
        self._page_counts[domain] = self._page_counts.get(domain, 0) + 1
        encoding = _charset_from_content_type(content_type)
        return {
            "url": getattr(response, "url", normalized_url) or normalized_url,
            "html": bytes(body).decode(encoding, errors="replace"),
        }

    def collect(self, home_url, *, country):
        self._page_counts = {}
        pages = [self.fetch_page(home_url)]
        home_domain = _company_domain(urlsplit(pages[0]["url"]).hostname)
        for link in self._candidate_links(pages[0]["html"], pages[0]["url"]):
            if len(pages) >= MAX_PAGES_PER_DOMAIN:
                break
            if _company_domain(urlsplit(link).hostname) != home_domain:
                continue
            try:
                pages.append(self.fetch_page(link))
            except (LeadDiscoveryError, requests.RequestException, TimeoutError):
                continue
        return self._extract_evidence(pages, home_domain, country)

    def _validate_url(self, url):
        parts = urlsplit(str(url or "").strip())
        if parts.scheme.casefold() != "https":
            raise UnsafeUrlError("only HTTPS URLs are allowed")
        if not parts.hostname or parts.username or parts.password:
            raise UnsafeUrlError("URL must contain a public hostname")
        path = unquote(parts.path or "/").casefold()
        if any(path == term or path.startswith(f"{term}/") for term in LOGIN_PATH_TERMS):
            raise UnsafeUrlError("login and account pages are not collected")
        self._assert_public_host(parts.hostname)
        return urlunsplit(
            ("https", parts.netloc, parts.path or "/", parts.query, "")
        )

    def _assert_public_host(self, host):
        normalized = host.rstrip(".").casefold()
        try:
            literal = ipaddress.ip_address(normalized)
            addresses = [literal]
        except ValueError:
            addresses = []
            resolution_errors = []
            for record_type in ("A", "AAAA"):
                try:
                    addresses.extend(
                        ipaddress.ip_address(str(value).rstrip("."))
                        for value in self.resolver.resolve(normalized, record_type)
                    )
                except Exception as exc:
                    resolution_errors.append(exc)
            if not addresses:
                raise UnsafeUrlError(f"hostname did not resolve: {normalized}") from (
                    resolution_errors[-1] if resolution_errors else None
                )
        if any(not address.is_global for address in addresses):
            raise UnsafeUrlError("hostname resolves to a non-public address")

    def _robots_allows(self, url):
        parts = urlsplit(url)
        origin = f"https://{parts.netloc}"
        parser = self._robots_cache.get(origin)
        if parser is None:
            robots_url = f"{origin}/robots.txt"
            try:
                response = self._get_with_safe_redirects(robots_url)
            except (LeadDiscoveryError, requests.RequestException, TimeoutError):
                return False
            parser = RobotFileParser()
            parser.set_url(robots_url)
            if 200 <= response.status_code < 300:
                body = _read_limited_text(response, MAX_RESPONSE_BYTES)
                parser.parse(body.splitlines())
            elif response.status_code in {401, 403}:
                parser.parse(["User-agent: *", "Disallow: /"])
            else:
                parser.parse(["User-agent: *", "Allow: /"])
            self._robots_cache[origin] = parser
        return parser.can_fetch(USER_AGENT, url)

    def _get_with_safe_redirects(self, url):
        current_url = self._validate_url(url)
        for _ in range(MAX_REDIRECTS + 1):
            try:
                response = self.session.get(
                    current_url,
                    headers={
                        "User-Agent": USER_AGENT,
                        "Accept": "text/html, text/plain;q=0.5",
                    },
                    timeout=10,
                    stream=True,
                    allow_redirects=False,
                )
            except requests.Timeout as exc:
                raise TimeoutError("public page request timed out") from exc
            except requests.RequestException as exc:
                raise LeadDiscoveryError("public page request failed") from exc
            if response.status_code not in {301, 302, 303, 307, 308}:
                if not getattr(response, "url", None):
                    response.url = current_url
                return response
            location = response.headers.get("Location")
            if not location:
                raise LeadDiscoveryError("redirect response has no location")
            current_url = self._validate_url(urljoin(current_url, location))
        raise LeadDiscoveryError("too many redirects")

    def _candidate_links(self, html, base_url):
        soup = BeautifulSoup(html, "html.parser")
        ranked = []
        seen = set()
        for anchor in soup.find_all("a", href=True):
            href = anchor.get("href", "").strip()
            if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
                continue
            absolute = urljoin(base_url, href)
            parts = urlsplit(absolute)
            path_text = f"{parts.path} {anchor.get_text(' ', strip=True)}".casefold()
            if any(term in path_text for term in LOGIN_PATH_TERMS):
                continue
            if any(term in path_text for term in SERVICE_LINK_TERMS):
                rank = 0
            elif any(term in path_text for term in CONTACT_LINK_TERMS):
                rank = 1
            else:
                continue
            clean = urlunsplit((parts.scheme, parts.netloc, parts.path or "/", parts.query, ""))
            if clean not in seen:
                seen.add(clean)
                ranked.append((rank, clean))
        ranked.sort(key=lambda item: item[0])
        first_service = next((url for rank, url in ranked if rank == 0), None)
        first_contact = next((url for rank, url in ranked if rank == 1), None)
        preferred = [url for url in (first_service, first_contact) if url]
        preferred.extend(url for _, url in ranked if url not in preferred)
        return preferred

    def _extract_evidence(self, pages, domain, country):
        company_name = ""
        segment_signals = []
        service_evidence = []
        contacts = []
        anti_solicitation_found = False
        last_updated_signal = ""

        for page in pages:
            soup = BeautifulSoup(page["html"], "html.parser")
            if not company_name:
                company_name = _company_name(soup, domain)
            visible_text = " ".join(soup.stripped_strings)
            lowered = visible_text.casefold()
            for phrase in SEGMENT_PHRASES:
                if phrase in lowered and phrase not in segment_signals:
                    segment_signals.append(phrase)
            if any(phrase in lowered for phrase in ANTI_SOLICITATION_PHRASES):
                anti_solicitation_found = True
            if not last_updated_signal:
                last_updated_signal = _last_updated_signal(soup, visible_text)
            relevant_phrases = [
                phrase for phrase in SEGMENT_PHRASES if phrase in lowered
            ]
            if relevant_phrases:
                service_evidence.append(
                    {
                        "url": page["url"],
                        "text": _evidence_snippet(visible_text, relevant_phrases[0]),
                    }
                )
            contacts.extend(_mailto_contacts(soup, page["url"]))

        contact = self._select_contact(contacts, domain)
        return {
            "company_name": company_name,
            "domain": domain,
            "country": str(country or "").casefold(),
            "segment_signals": segment_signals,
            "service_evidence": service_evidence,
            "contact_name": contact.get("name", ""),
            "contact_email": contact.get("email", ""),
            "contact_source_url": contact.get("source_url", ""),
            "anti_solicitation_found": anti_solicitation_found,
            "last_updated_signal": last_updated_signal,
            "mx_verified_at": contact.get("mx_verified_at", ""),
        }

    def _select_contact(self, contacts, domain):
        eligible = []
        for contact in contacts:
            email = contact["email"]
            localpart, email_domain = email.rsplit("@", 1)
            if email_domain in PERSONAL_EMAIL_DOMAINS:
                continue
            if _company_domain(email_domain) != domain:
                continue
            role = re.split(r"[+._-]", localpart, maxsplit=1)[0]
            if role in DISALLOWED_ROLE_LOCALPARTS:
                continue
            eligible.append(
                (
                    _contact_rank(localpart, contact.get("context", "")),
                    contact,
                )
            )
        eligible.sort(key=lambda item: item[0])
        for _, contact in eligible:
            email_domain = contact["email"].rsplit("@", 1)[-1]
            try:
                records = list(self.resolver.resolve(email_domain, "MX"))
            except Exception:
                continue
            if not records:
                continue
            return {
                **contact,
                "mx_verified_at": self.now(),
            }
        return {}


def _company_domain(host):
    normalized = str(host or "").rstrip(".").casefold()
    return normalized[4:] if normalized.startswith("www.") else normalized


def _integer_header(value):
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _charset_from_content_type(content_type):
    match = re.search(r"charset=([a-z0-9._-]+)", content_type, re.I)
    return match.group(1) if match else "utf-8"


def _read_limited_text(response, limit):
    body = bytearray()
    for chunk in response.iter_content(chunk_size=65536):
        if not chunk:
            continue
        body.extend(chunk)
        if len(body) > limit:
            raise ContentTooLargeError("response exceeds 1 MiB")
    return bytes(body).decode("utf-8", errors="replace")


def _company_name(soup, domain):
    site_name = soup.find("meta", attrs={"property": "og:site_name"})
    if site_name and site_name.get("content", "").strip():
        return site_name["content"].strip()
    for tag_name in ("title", "h1"):
        tag = soup.find(tag_name)
        if tag and tag.get_text(" ", strip=True):
            return tag.get_text(" ", strip=True).split("|", 1)[0].strip()
    return domain


def _last_updated_signal(soup, visible_text):
    time_tag = soup.find("time", datetime=True)
    if time_tag:
        return time_tag.get("datetime", "").strip()
    modified = soup.find("meta", attrs={"property": "article:modified_time"})
    if modified:
        return modified.get("content", "").strip()
    match = re.search(r"\b20\d{2}[-/]\d{1,2}[-/]\d{1,2}\b", visible_text)
    return match.group(0) if match else ""


def _evidence_snippet(text, phrase):
    index = text.casefold().find(phrase)
    start = max(0, index - 100)
    end = min(len(text), index + len(phrase) + 180)
    return text[start:end].strip()


def _mailto_contacts(soup, source_url):
    contacts = []
    for anchor in soup.find_all("a", href=True):
        if anchor.has_attr("hidden") or anchor.get("aria-hidden") == "true":
            continue
        style = anchor.get("style", "").replace(" ", "").casefold()
        if "display:none" in style or "visibility:hidden" in style:
            continue
        href = anchor.get("href", "").strip()
        if not href.casefold().startswith("mailto:"):
            continue
        raw = unquote(href[7:].split("?", 1)[0]).strip()
        for candidate in re.split(r"[,;]", raw):
            email = candidate.strip().casefold()
            if not re.fullmatch(
                r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9.-]+\.[a-z]{2,}",
                email,
                re.I,
            ):
                continue
            context = anchor.get_text(" ", strip=True)
            parent_text = anchor.parent.get_text(" ", strip=True) if anchor.parent else ""
            contacts.append(
                {
                    "name": _contact_name(email, f"{context} {parent_text}"),
                    "email": email,
                    "source_url": source_url,
                    "context": f"{context} {parent_text}",
                }
            )
    return contacts


def _contact_name(email, context):
    localpart = email.split("@", 1)[0]
    lowered = context.casefold()
    for label in ("founder", "cto", "ceo", "technical lead", "partnerships"):
        if label in lowered or localpart == label.replace(" ", ""):
            return label.title()
    return ""


def _contact_rank(localpart, context):
    normalized = re.split(r"[+._-]", localpart, maxsplit=1)[0]
    try:
        localpart_rank = PREFERRED_LOCALPARTS.index(normalized)
    except ValueError:
        localpart_rank = len(PREFERRED_LOCALPARTS)
    context_lower = context.casefold()
    context_rank = 0 if any(
        term in context_lower
        for term in ("founder", "cto", "technical lead", "partnership")
    ) else 1
    return context_rank, localpart_rank, localpart
