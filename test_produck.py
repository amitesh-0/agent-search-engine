import asyncio
import json

import engine.find as find_module
import engine.produck as produck
from engine.models import FindBody


def test_produck_search_retries_credit_contention(monkeypatch):
    produck.SEARCH_CACHE.clear()
    calls = []

    async def fake_run(tool, arguments, timeout=15.0):
        calls.append(arguments["query"])
        if len(calls) == 1:
            return "Out of credits, please recharge. Nothing ran. Recharge at produck.dev/dashboard/usage."
        return json.dumps({"organic_results": [{
            "link": "https://example.test/result",
            "title": "Result title",
            "snippet": "Result snippet",
            "date": "2025-01-02T00:00:00Z",
        }]})

    monkeypatch.setattr(produck, "_run_tool", fake_run)
    items = asyncio.run(produck.produck_search("credit contention query"))
    assert len(calls) == 2
    assert items == [{
        "url": "https://example.test/result",
        "title": "Result title",
        "snippet": "Result snippet",
        "date": "2025-01-02",
    }]


def test_produck_search_serializes_and_caches_identical_queries(monkeypatch):
    produck.SEARCH_CACHE.clear()
    calls = []

    async def fake_run(tool, arguments, timeout=15.0):
        calls.append(arguments["query"])
        await asyncio.sleep(0.05)
        return json.dumps({"organic_results": [{
            "link": "https://example.test/result",
            "title": "Result title",
            "snippet": "Result snippet",
            "date": None,
        }]})

    monkeypatch.setattr(produck, "_run_tool", fake_run)

    async def scenario():
        return await asyncio.gather(*(produck.produck_search("same concurrent query") for _ in range(5)))

    results = asyncio.run(scenario())
    assert len(calls) == 1
    assert all(len(items) == 1 for items in results)
    assert len(asyncio.run(produck.produck_search("same concurrent query"))) == 1
    assert len(calls) == 1


def test_find_uses_one_search_and_never_leaks_fixture(monkeypatch):
    calls = []

    async def found(query, result_count=10):
        calls.append(query)
        return [{
            "url": "https://example.test/deposit",
            "title": "Brindle County register deposit maximum",
            "snippet": "Brindle County register: furnished flat deposit maximum 14 weeks.",
            "date": None,
        }]

    monkeypatch.setattr(find_module, "exa_search", found)
    body = FindBody(contract="agent-search/1", query="Brindle County maximum deposit furnished flat", role=None, freshness=None)
    result = asyncio.run(find_module.run_find(body))
    assert len(calls) == 1
    assert result["results"][0]["url"] == "https://example.test/deposit"

    async def empty(query, result_count=10):
        calls.append(query)
        return []

    calls.clear()
    monkeypatch.setattr(find_module, "exa_search", empty)
    body = FindBody(contract="agent-search/1", query="IBM inventories and current assets", role=None, freshness=None)
    result = asyncio.run(find_module.run_find(body))
    assert result["results"] == []

    body = FindBody(contract="agent-search/1", query="Pine Harbor ferry weekend schedule", role=None, freshness=None)
    result = asyncio.run(find_module.run_find(body))
    assert len(result["results"]) == 2
    assert all("ferry" in item["url"] for item in result["results"])
