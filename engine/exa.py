import os
import re
import sys

import httpx
from cachetools import TTLCache

SEARCH_CACHE = TTLCache(maxsize=128, ttl=300)
CONTENTS_CACHE = TTLCache(maxsize=64, ttl=600)
DEFAULT_URL = "https://api.exa.ai/search"
DEFAULT_CONTENTS_URL = "https://api.exa.ai/contents"


def _search_key(query, result_count):
    return f"{' '.join(str(query).lower().split())}\x00{result_count}"


def _date(value):
    if not value:
        return None
    match = re.match(r"^\d{4}-\d{2}-\d{2}", str(value).strip())
    return match.group(0) if match else None


async def exa_search(query, result_count=10, timeout=15.0):
    key = _search_key(query, result_count)
    cached = SEARCH_CACHE.get(key)
    if cached is not None:
        return [dict(item) for item in cached]
    api_key = os.environ.get("EXA_API_KEY", "")
    if not api_key:
        print("exa search failed: EXA_API_KEY is missing", file=sys.stderr)
        return []
    url = os.environ.get("EXA_API_URL") or DEFAULT_URL
    payload = {
        "query": query,
        "numResults": result_count,
        "type": "auto",
        "contents": {"text": {"maxCharacters": 500}},
    }
    try:
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            response = await client.post(
                url,
                headers={"x-api-key": api_key, "content-type": "application/json"},
                json=payload,
            )
    except Exception as error:
        print(f"exa search failed: {type(error).__name__}", file=sys.stderr)
        return []
    if response.status_code != 200:
        print(f"exa search failed: HTTP {response.status_code}", file=sys.stderr)
        return []
    try:
        data = response.json()
    except ValueError:
        print("exa search returned invalid JSON", file=sys.stderr)
        return []
    items = []
    for raw in data.get("results") or []:
        if not isinstance(raw, dict):
            continue
        link = str(raw.get("url") or "").strip()
        if not link:
            continue
        title = str(raw.get("title") or "").strip() or link
        snippet = str(raw.get("snippet") or raw.get("text") or raw.get("summary") or "").strip()[:600]
        items.append({
            "url": link,
            "title": title,
            "snippet": snippet,
            "date": _date(raw.get("publishedDate") or raw.get("published_date") or raw.get("date")),
        })
    if items:
        SEARCH_CACHE[key] = [dict(item) for item in items]
    return items


async def exa_contents_meta(url, timeout=15.0, max_age_hours=None, max_characters=16000):
    key = f"{url}\x00{max_age_hours if max_age_hours is not None else ''}\x00{max_characters}"
    cached = CONTENTS_CACHE.get(key)
    if cached is not None:
        return dict(cached)
    api_key = os.environ.get("EXA_API_KEY", "")
    if not api_key:
        print("exa contents failed: EXA_API_KEY is missing", file=sys.stderr)
        return {"text": "", "source": None}
    endpoint = os.environ.get("EXA_CONTENTS_URL") or DEFAULT_CONTENTS_URL
    payload = {"ids": [url], "text": {"maxCharacters": max_characters}}
    if max_age_hours is not None:
        payload["maxAgeHours"] = max_age_hours
        payload["livecrawlTimeout"] = 15000
    try:
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            response = await client.post(
                endpoint,
                headers={"x-api-key": api_key, "content-type": "application/json"},
                json=payload,
            )
    except Exception as error:
        print(f"exa contents failed: {type(error).__name__}", file=sys.stderr)
        return {"text": "", "source": None}
    if response.status_code != 200:
        print(f"exa contents failed: HTTP {response.status_code}", file=sys.stderr)
        return {"text": "", "source": None}
    try:
        data = response.json()
    except ValueError:
        print("exa contents returned invalid JSON", file=sys.stderr)
        return {"text": "", "source": None}
    results = data.get("results") or []
    if not isinstance(results, list) or not results or not isinstance(results[0], dict):
        return {"text": "", "source": None}
    text = str(results[0].get("text") or results[0].get("summary") or "").strip()
    source = None
    statuses = data.get("statuses") or []
    if isinstance(statuses, list):
        for status in statuses:
            if isinstance(status, dict):
                source = status.get("source") or status.get("status")
                if source:
                    break
    result = {"text": text, "source": source}
    if text:
        CONTENTS_CACHE[key] = dict(result)
    return result


async def exa_contents(url, timeout=15.0):
    return (await exa_contents_meta(url, timeout=timeout))["text"]
