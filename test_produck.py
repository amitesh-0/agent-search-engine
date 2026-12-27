import asyncio
import json

import engine.find as find_module
import engine.produck as produck
from engine.models import FindBody
from engine.search import bridge_entities, is_multihop_query, second_hop_query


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


def test_multihop_find_runs_one_second_hop(monkeypatch):
    calls = []

    async def found(query, result_count=10):
        calls.append(query)
        if len(calls) == 1:
            return [{
                "url": "https://example.test/eiffel",
                "title": "Eiffel Tower",
                "snippet": "The Eiffel Tower is named after Gustave Eiffel, a French engineer.",
                "date": None,
            }]
        return [{
            "url": "https://example.test/gustave",
            "title": "Gustave Eiffel biography",
            "snippet": "Gustave Eiffel was born in 1832 in Dijon.",
            "date": None,
        }]

    monkeypatch.setattr(find_module, "exa_search", found)

    async def no_wiki(query, limit=3):
        return []

    monkeypatch.setattr(find_module, "wikipedia_sources", no_wiki)
    body = FindBody(
        contract="agent-search/1",
        query="biography birth year of the engineer the Eiffel Tower is named for",
        role=None,
        freshness=None,
    )
    result = asyncio.run(find_module.run_find(body))
    assert len(calls) == 2
    assert any("gustave" in entry["url"] for entry in result["results"])


def test_multihop_preserves_both_hops_and_deduplicates_canonical_urls(monkeypatch):
    calls = []

    async def found(query, result_count=10):
        calls.append(query)
        if len(calls) == 1:
            return [
                {
                    "url": "https://example.test/eiffel?utm_source=first",
                    "title": "Eiffel Tower",
                    "snippet": "The Eiffel Tower is named after Gustave Eiffel, a French engineer.",
                    "date": None,
                },
                {
                    "url": "https://example.test/eiffel/?utm_medium=duplicate",
                    "title": "Eiffel Tower duplicate",
                    "snippet": "The Eiffel Tower duplicate snippet.",
                    "date": None,
                },
            ]
        return [
            {
                "url": "https://example.test/gustave",
                "title": "Gustave Eiffel biography",
                "snippet": "Gustave Eiffel was born in 1832 in Dijon.",
                "date": None,
            },
            {
                "url": "https://example.test/eiffel",
                "title": "Eiffel Tower",
                "snippet": "The Eiffel Tower is in Paris.",
                "date": None,
            },
        ]

    monkeypatch.setattr(find_module, "exa_search", found)

    async def no_wiki(query, limit=3):
        return []

    monkeypatch.setattr(find_module, "wikipedia_sources", no_wiki)
    body = FindBody(
        contract="agent-search/1",
        query="biography birth year of the engineer the Eiffel Tower is named for",
        role=None,
        freshness=None,
    )
    result = asyncio.run(find_module.run_find(body))
    assert len(calls) == 2
    assert calls[1].startswith("Gustave Eiffel ")
    urls = [entry["url"] for entry in result["results"]]
    assert len(urls) == len(set(urls))
    assert any("eiffel" in url for url in urls)
    assert any("gustave" in url for url in urls)


def test_single_hop_queries_keep_one_exa_call_and_multihop_detection(monkeypatch):
    assert not is_multihop_query("Who is the CEO of Microsoft?")
    assert not is_multihop_query("history of the Eiffel Tower")
    assert not is_multihop_query("first stable Go release as of March 1 2025")
    assert is_multihop_query("biography birth year of the engineer the Eiffel Tower is named for")
    assert is_multihop_query("Which engineer designed the Eiffel Tower and where was he born?")
    assert is_multihop_query("Common connection between the Eiffel Tower and the Statue of Liberty")

    calls = []

    async def found(query, result_count=10):
        calls.append(query)
        return [{
            "url": "https://example.test/microsoft-ceo",
            "title": "Microsoft CEO",
            "snippet": "Microsoft CEO Satya Nadella leads the company.",
            "date": None,
        }]

    monkeypatch.setattr(find_module, "exa_search", found)
    body = FindBody(contract="agent-search/1", query="Who is the CEO of Microsoft?", role=None, freshness=None)
    result = asyncio.run(find_module.run_find(body))
    assert len(calls) == 1
    assert result["results"][0]["url"] == "https://example.test/microsoft-ceo"

    bridges = bridge_entities(
        [{
            "url": "https://example.test/eiffel",
            "title": "The Eiffel Tower",
            "snippet": "The Eiffel Tower was designed by Gustave Eiffel and stands in Paris.",
            "date": None,
        }],
        "biography birth year of the engineer the Eiffel Tower is named for",
    )
    assert bridges[0] == "Gustave Eiffel"
    assert second_hop_query("Gustave Eiffel", "biography birth year of the engineer the Eiffel Tower is named for") == (
        "Gustave Eiffel biography birth engineer Eiffel Tower named"
    )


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
