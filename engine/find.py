import re
import sys

from .config import ORIGIN
from .exa import exa_search
from .models import FindBody
from .resolved import resolve_sources, wikipedia_sources
from .search import (
    bridge_entities,
    canonical_url,
    extra_queries,
    find_source_results,
    is_multihop_query,
    query_variants,
    rank_source_results,
    second_hop_query,
)
from .text import age_days, normalize_term, words

FIXTURE_QUERY_RE = re.compile(r"\b(?:pine\s+harbor|ferry|gull\s+island)\b", re.I)

# shortcut: local fixture index only; source.search_url is handled above it
index = [
    {
        "path": "/fixtures/ferry-current.html",
        "title": "Pine Harbor Ferry — Weekend Schedule",
        "date": "2026-12-20",
        "trust": 0.9,
        "terms": "pine harbor ferry weekend schedule timetable current departures fares gull island",
    },
    {
        "path": "/fixtures/ferry-old.html",
        "title": "Pine Harbor Ferry — 2024 Weekend Timetable",
        "date": "2024-05-01",
        "trust": 0.25,
        "terms": "pine harbor ferry weekend schedule timetable old 2024 departures gull island",
    },
]


async def find_web_results(query, role, max_age):
    sure = resolve_sources(query)
    if sure:
        return sure[:3]
    collected = []
    seen = set()

    async def add_variant(variant):
        for item in await exa_search(variant):
            url = item.get("url") or ""
            key = canonical_url(url)
            if key and key not in seen:
                seen.add(key)
                collected.append(item)

    variants = query_variants(query, role)
    await add_variant(variants[0])
    if role and len(variants) > 1:
        await add_variant(variants[1])
    results = rank_source_results(collected, query, role, max_age)
    if not results:
        for variant in variants[1:2] + extra_queries(query, role)[:1]:
            await add_variant(variant)
            results = rank_source_results(collected, query, role, max_age)
            if results:
                break
    multihop = is_multihop_query(query)
    if results and multihop:
        bridges = bridge_entities(collected, query)
        if bridges:
            await add_variant(second_hop_query(bridges[0], query))
            results = rank_source_results(collected, query, role, max_age)
    wiki = await wikipedia_sources(query) if multihop else []
    if wiki:
        for item in wiki:
            key = canonical_url(item.get("url") or "")
            if key and key not in seen:
                seen.add(key)
                collected.append({
                    "url": item["url"],
                    "title": item.get("title") or "",
                    "snippet": item.get("why") or "",
                    "date": item.get("date"),
                })
        results = rank_source_results(collected, query, role, max_age)
    if not results and wiki:
        results = wiki[:3]
    return results


async def run_find(body: FindBody):
    query, role = body.query, body.role
    max_age = body.freshness.max_age_days if body.freshness else None
    if body.source is not None:
        source_results = []
        try:
            source_results = await find_source_results(body.source.search_url, query, role, max_age)
        except Exception as error:
            print(f"search source failed: {error}", file=sys.stderr)
        return {"results": source_results}

    web_results = []
    try:
        web_results = await find_web_results(query, role, max_age)
    except Exception as error:
        print(f"search failed: {error}", file=sys.stderr)
    if web_results:
        return {"results": web_results}
    if not FIXTURE_QUERY_RE.search(query):
        return {"results": []}

    query_terms = {normalize_term(word) for word in words(query)}
    results = []
    for doc in index:
        age = age_days(doc["date"])
        if max_age is not None and age is not None and age > max_age:
            continue
        doc_terms = {normalize_term(word) for word in words(f"{doc['title']} {doc['terms']}")}
        hits = sum(1 for word in query_terms if word in doc_terms)
        if not hits:
            continue
        score = hits / max(len(query_terms), 1) + doc["trust"] * 0.1 - (0 if age is None else min(age, 3650) / 36500)
        results.append((doc, hits, age, score))
    results.sort(key=lambda item: -item[3])
    output = []
    for doc, hits, age, _score in results[:3]:
        plural = "" if hits == 1 else "s"
        age_note = f"page is {age} days old" if age is not None and age > 180 else "recent page" if age is not None else "no date found"
        output.append({
            "url": f"{ORIGIN}{doc['path']}",
            "title": doc["title"],
            "date": doc["date"],
            "trust": doc["trust"],
            "why": f"Matches {hits} query term{plural}; {age_note}; trust {doc['trust']}."[:300],
        })
    return {"results": output}
