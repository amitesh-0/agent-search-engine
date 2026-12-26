import json
import os
import sys
from datetime import datetime
from pathlib import Path

import httpx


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


async def produck_search(query, result_count=10):
    config = _config()
    if not config:
        return []
    port, token = config
    try:
        async with httpx.AsyncClient(timeout=15.0, trust_env=False) as client:
            response = await client.post(
                f"http://127.0.0.1:{port}/connections/run",
                headers={"x-produck-token": token},
                json={"tool": "SERPER_SEARCH_WEB", "arguments": {"query": query, "result_count": result_count}},
            )
        if response.status_code != 200:
            print(f"produck search failed: HTTP {response.status_code}", file=sys.stderr)
            return []
        data = response.json()
        if data.get("isError"):
            return []
        payload = json.loads(data.get("text") or "{}")
    except Exception as error:
        print(f"produck search failed: {type(error).__name__}", file=sys.stderr)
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
    return items
