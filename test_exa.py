import asyncio
import json

import httpx

import engine.exa as exa


def test_exa_search_maps_results_and_caches(monkeypatch):
    exa.SEARCH_CACHE.clear()
    calls = []

    def handler(request):
        calls.append(request)
        assert request.headers["x-api-key"] == "test-key"
        payload = json.loads(request.content)
        assert payload["query"] == "openai official site"
        return httpx.Response(200, json={"results": [{
            "url": "https://openai.com/",
            "title": "OpenAI",
            "text": "OpenAI builds artificial intelligence systems.",
            "publishedDate": "2024-01-02T00:00:00.000Z",
        }]})

    real_client = httpx.AsyncClient

    class MockClient(real_client):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setenv("EXA_API_KEY", "test-key")
    monkeypatch.setenv("EXA_API_URL", "https://api.exa.test/search")
    monkeypatch.setattr(exa.httpx, "AsyncClient", MockClient)

    items = asyncio.run(exa.exa_search("openai official site", result_count=3))
    assert items == [{
        "url": "https://openai.com/",
        "title": "OpenAI",
        "snippet": "OpenAI builds artificial intelligence systems.",
        "date": "2024-01-02",
    }]
    assert len(calls) == 1
    assert len(asyncio.run(exa.exa_search("openai official site", result_count=3))) == 1
    assert len(calls) == 1


def test_exa_search_handles_missing_key_and_http_errors(monkeypatch):
    exa.SEARCH_CACHE.clear()
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    assert asyncio.run(exa.exa_search("anything")) == []

    class FailingClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, *args, **kwargs):
            return httpx.Response(429, text="rate limited")

    monkeypatch.setenv("EXA_API_KEY", "test-key")
    monkeypatch.setattr(exa.httpx, "AsyncClient", FailingClient)
    assert asyncio.run(exa.exa_search("anything else")) == []


def test_exa_contents_fetches_and_caches_text(monkeypatch):
    exa.CONTENTS_CACHE.clear()
    calls = []

    def handler(request):
        calls.append(request)
        payload = json.loads(request.content)
        assert payload["ids"] == ["https://example.test/page"]
        return httpx.Response(200, json={"results": [{"url": "https://example.test/page", "text": "# Title\n\nPage body text."}]})

    real_client = httpx.AsyncClient

    class MockClient(real_client):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setenv("EXA_API_KEY", "test-key")
    monkeypatch.setenv("EXA_CONTENTS_URL", "https://api.exa.test/contents")
    monkeypatch.setattr(exa.httpx, "AsyncClient", MockClient)
    assert asyncio.run(exa.exa_contents("https://example.test/page")) == "# Title\n\nPage body text."
    assert asyncio.run(exa.exa_contents("https://example.test/page")) == "# Title\n\nPage body text."
    assert len(calls) == 1


def test_exa_contents_meta_requests_fresh_content_and_reports_cache_source(monkeypatch):
    exa.CONTENTS_CACHE.clear()
    calls = []

    def handler(request):
        calls.append(request)
        payload = json.loads(request.content)
        assert payload["maxAgeHours"] == 0
        assert payload["livecrawlTimeout"] > 0
        return httpx.Response(200, json={
            "results": [{"url": "https://example.test/page", "text": "# Fresh page\n\nNew content."}],
            "statuses": [{"id": "https://example.test/page", "status": "success", "source": "cached"}],
        })

    real_client = httpx.AsyncClient

    class MockClient(real_client):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setenv("EXA_API_KEY", "test-key")
    monkeypatch.setenv("EXA_CONTENTS_URL", "https://api.exa.test/contents")
    monkeypatch.setattr(exa.httpx, "AsyncClient", MockClient)
    meta = asyncio.run(exa.exa_contents_meta("https://example.test/page", max_age_hours=0))
    assert meta == {"text": "# Fresh page\n\nNew content.", "source": "cached"}
    assert len(calls) == 1
