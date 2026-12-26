import hashlib
import json
import re
from http.cookies import SimpleCookie
from urllib.parse import urljoin, urlsplit

import httpx
from cachetools import LRUCache

from .config import MAX_PAGE_BYTES, EngineError
from .extract import inspect_page, needs_login, soup_of

cache = LRUCache(maxsize=100)
USER_AGENT = "flame-agent-search/0.1"


def origin_of(url):
    parts = urlsplit(url)
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}"


def make_client(url=None, account=None):
    client = httpx.AsyncClient(
        follow_redirects=True,
        max_redirects=5,
        timeout=8.0,
        trust_env=False,
        headers={"user-agent": USER_AGENT},
    )
    cookie = account.get("cookie") if isinstance(account, dict) else None
    if url and isinstance(cookie, str):
        host = urlsplit(url).hostname
        parsed = SimpleCookie()
        try:
            parsed.load(cookie)
        except Exception:
            parsed = SimpleCookie()
        for name, morsel in parsed.items():
            client.cookies.set(name, morsel.value, domain=host)
    return client


async def read_limited(response, max_bytes=MAX_PAGE_BYTES):
    buffer = bytearray()
    truncated = False
    async for chunk in response.aiter_bytes():
        if len(buffer) + len(chunk) > max_bytes:
            buffer.extend(chunk[: max_bytes - len(buffer)])
            truncated = True
            break
        buffer.extend(chunk)
    return bytes(buffer).decode("utf-8", "replace"), truncated


async def fetch_text(client, url, max_bytes=MAX_PAGE_BYTES):
    try:
        async with client.stream("GET", url) as response:
            text, truncated = await read_limited(response, max_bytes)
            return response.status_code, text, truncated
    except httpx.TooManyRedirects as error:
        raise EngineError("blocked", "Too many redirects.") from error
    except (httpx.HTTPError, ValueError) as error:
        raise EngineError("blocked", "Could not fetch the page.") from error


async def login(client, page_url, account):
    page_origin = origin_of(page_url)
    login_url = urljoin(page_url, account.get("login_url") or "/login")
    if origin_of(login_url) != page_origin:
        return
    try:
        status, text, _ = await fetch_text(client, login_url)
        if not (200 <= status < 300):
            return
        form = soup_of(text).find("form")
        if not form:
            return
        action = form.get("action") or urlsplit(login_url).path
        post_url = urljoin(login_url, action)
        if origin_of(post_url) != page_origin:
            return
        fields = {}
        has_username = False
        has_password = False
        for input_tag in form.find_all("input"):
            name = input_tag.get("name")
            if not name:
                continue
            input_type = (input_tag.get("type") or "text").lower()
            if input_type == "password":
                fields[name] = account.get("password") or ""
                has_password = True
            elif re.search(r"user|email|login", name, re.I) or input_type == "email":
                fields[name] = account.get("username") or ""
                has_username = True
            elif input_type == "hidden":
                fields[name] = input_tag.get("value") or ""
        if not has_username and account.get("username"):
            fields["username"] = account["username"]
        if not has_password and account.get("password"):
            fields["password"] = account["password"]
        async with client.stream("POST", post_url, data=fields) as response:
            await read_limited(response)
    except Exception:
        return


def page_error(status):
    if status == 404:
        raise EngineError("not_found", "Page not found.")
    if not (200 <= status < 300):
        raise EngineError("blocked", f"Page returned HTTP {status}.")


async def fetch_page(url, account):
    try:
        parts = urlsplit(url)
        if not parts.scheme or not parts.netloc:
            raise ValueError("invalid URL")
    except Exception as error:
        raise EngineError("unsupported", "url must be a valid HTTP(S) URL.") from error
    if parts.scheme not in ("http", "https"):
        raise EngineError("unsupported", "Only HTTP(S) URLs are supported.")
    account = account if isinstance(account, dict) else {}
    async with make_client(url, account) as client:
        status, text, truncated = await fetch_text(client, url)
        page_error(status)
        if (account.get("username") or account.get("password")) and needs_login(text):
            await login(client, url, account)
            try:
                retry_status, retry_text, retry_truncated = await fetch_text(client, url)
                if 200 <= retry_status < 300:
                    text, truncated = retry_text, retry_truncated
            except EngineError:
                pass
        return text, truncated


def cache_key(url, account):
    if not account:
        return url
    digest = hashlib.sha256(json.dumps(account, sort_keys=True, default=str).encode("utf-8")).hexdigest()
    return f"{url}#{digest}"


async def get_page(url, account):
    key = cache_key(url, account)
    if key in cache:
        return cache[key]
    text, truncated = await fetch_page(url, account)
    page = inspect_page(text, truncated)
    cache[key] = page
    return page
