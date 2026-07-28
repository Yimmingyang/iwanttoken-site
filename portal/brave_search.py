from __future__ import annotations

import os

import requests


BRAVE_SEARCH_URL = "https://api.search.brave.com/res/v1/web/search"
ALLOWED_COUNTRIES = frozenset({"us", "ca", "gb", "au"})
MAX_SEARCHES_PER_RUN = 5


class BraveSearchError(RuntimeError):
    pass


class BraveAuthenticationError(BraveSearchError):
    pass


class BraveRateLimitError(BraveSearchError):
    pass


class BraveSearchTimeout(BraveSearchError):
    pass


class BraveSearchClient:
    def __init__(self, api_key, *, session=None):
        self.api_key = str(api_key or "").strip()
        if not self.api_key:
            raise ValueError("BRAVE_SEARCH_API_KEY is required")
        self.session = session or requests.Session()

    @classmethod
    def from_env(cls, **kwargs):
        return cls(os.environ.get("BRAVE_SEARCH_API_KEY"), **kwargs)

    def search(self, query, *, country):
        normalized_country = str(country or "").strip().casefold()
        if normalized_country not in ALLOWED_COUNTRIES:
            raise ValueError("country must be one of: us, ca, gb, au")
        try:
            response = self.session.get(
                BRAVE_SEARCH_URL,
                headers={
                    "Accept": "application/json",
                    "X-Subscription-Token": self.api_key,
                },
                params={
                    "q": str(query),
                    "count": 20,
                    "search_lang": "en",
                    "safesearch": "strict",
                    "country": normalized_country,
                },
                timeout=10,
            )
        except requests.Timeout as exc:
            raise BraveSearchTimeout("Brave Search request timed out") from exc
        except requests.RequestException as exc:
            raise BraveSearchError("Brave Search request failed") from exc

        if response.status_code == 401:
            raise BraveAuthenticationError("Brave Search rejected the API key")
        if response.status_code == 429:
            raise BraveRateLimitError("Brave Search rate limit reached")
        if not 200 <= response.status_code < 300:
            raise BraveSearchError(
                f"Brave Search returned HTTP {response.status_code}"
            )

        try:
            payload = response.json() or {}
        except ValueError as exc:
            raise BraveSearchError("Brave Search returned invalid JSON") from exc
        results = payload.get("web", {}).get("results", [])
        if not isinstance(results, list):
            return []
        return [
            {
                "title": str(item.get("title", "")),
                "url": str(item.get("url", "")),
                "description": str(item.get("description", "")),
            }
            for item in results
            if isinstance(item, dict) and item.get("url")
        ]

    def search_many(self, queries, *, country):
        results = []
        for query in list(queries)[:MAX_SEARCHES_PER_RUN]:
            results.extend(self.search(query, country=country))
        return results
