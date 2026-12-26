import asyncio
import json
import os
import re
import sys
import time
import weakref
from datetime import datetime
from pathlib import Path

import httpx
from cachetools import TTLCache

SEARCH_CACHE = TTLCache(maxsize=128, ttl=300)
SEARCH_LOCKS = weakref.WeakKeyDictionary()


def _search_lock():
    loop = asyncio.get_running_loop()
    lock = SEARCH_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        SEARCH_LOCKS[loop] = lock
    return lock


def _search_key(query, result_count):
    return f"{' '.join(str(query).lower().split())}\x00{result_count}"


def _is_credit_error(text):
    value = (text or "").lower()
    return "out of credits" in value or "nothing ran" in value


def _config():
    path = Path(os.environ.get("PRODUCK_CONFIG") or Path.home() / ".produck" / "config.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    port, token = data.get("port"), data.get("hookToken")
    if not port or not token:
        return None
    return port, token


def _iso_date(value):
    if not value:
        return None
    text = str(value).strip()
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        pass
    for fmt in ("%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            pass
    return None


async def _run_tool(tool, arguments, timeout=15.0):
    config = _config()
    if not config:
        return None
    port, token = config
    try:
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            response = await client.post(
                f"http://127.0.0.1:{port}/connections/run",
                headers={"x-produck-token": token},
                json={"tool": tool, "arguments": arguments},
            )
        if response.status_code != 200:
            print(f"produck {tool} failed: HTTP {response.status_code}", file=sys.stderr)
            return None
        data = response.json()
        if data.get("isError"):
            return None
        return data.get("text") or ""
    except Exception as error:
        print(f"produck {tool} failed: {type(error).__name__}", file=sys.stderr)
        return None


def _parse_payload(text):
    try:
        return json.loads(text, strict=False)
    except (TypeError, ValueError):
        return None


def _salvage_markdown(text):
    match = re.search(r'"markdown"\s*:\s*"', text or "")
    if not match:
        return ""
    fragment = text[match.end():].rstrip()
    end = len(fragment)
    for index in range(len(fragment) - 1, -1, -1):
        if fragment[index] == '"' and (index == 0 or fragment[index - 1] != "\\"):
            end = index
            break
    fragment = fragment[:end]
    while fragment.endswith("\\"):
        fragment = fragment[:-1]
    try:
        return json.loads('"' + fragment + '"', strict=False)
    except ValueError:
        return fragment.replace("\\n", "\n").replace('\\"', '"')


async def produck_search(query, result_count=10):
    key = _search_key(query, result_count)
    cached = SEARCH_CACHE.get(key)
    if cached is not None:
        return [dict(item) for item in cached]
    async with _search_lock():
        cached = SEARCH_CACHE.get(key)
        if cached is not None:
            return [dict(item) for item in cached]
        for attempt in range(2):
            text = await _run_tool("SERPER_SEARCH_WEB", {"query": query, "result_count": result_count})
            if _is_credit_error(text):
                print("produck SERPER_SEARCH_WEB contended: out of credits response", file=sys.stderr)
                if attempt == 0:
                    await asyncio.sleep(0.5)
                    continue
                return []
            payload = _parse_payload(text)
            if not isinstance(payload, dict):
                if text is not None:
                    print("produck SERPER_SEARCH_WEB returned non-JSON text", file=sys.stderr)
                return []
            items = []
            for raw in payload.get("organic_results") or []:
                if not isinstance(raw, dict):
                    continue
                items.append({
                    "url": raw.get("link") or "",
                    "title": raw.get("title") or "",
                    "snippet": raw.get("snippet") or "",
                    "date": _iso_date(raw.get("date")),
                })
            if items:
                SEARCH_CACHE[key] = [dict(item) for item in items]
            return items
    return []


async def produck_scrape(url, timeout=7.0):
    started = time.monotonic()
    for attempt in range(2):
        # Only retry when the first failure was fast; a timed-out attempt has already spent the budget.
        if attempt and time.monotonic() - started >= 2.0:
            break
        text = await _run_tool("SERPER_SCRAPE_WEBPAGE", {"url": url}, timeout=timeout)
        payload = _parse_payload(text)
        if isinstance(payload, dict):
            result = payload.get("markdown") or payload.get("text") or ""
        else:
            result = _salvage_markdown(text)
        if result:
            return result
    return ""
