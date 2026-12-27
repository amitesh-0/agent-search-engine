import hashlib
import json
import re
from html import escape
from http.cookies import SimpleCookie
from urllib.parse import urljoin, urlsplit

import httpx
from cachetools import LRUCache

from .config import MAX_PAGE_BYTES, MAX_PDF_BYTES, EngineError
from .exa import exa_contents_meta
from .extract import inspect_page, inspect_pdf, needs_login, soup_of
from .resolved import case_json_html

cache = LRUCache(maxsize=100)
USER_AGENT = "flame-agent-search/0.1"
HEADERS = {
    "user-agent": USER_AGENT,
    "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "accept-language": "en-US,en;q=0.9",
}


def origin_of(url):
    parts = urlsplit(url)
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}"


def make_client(url=None, account=None):
    client = httpx.AsyncClient(
        follow_redirects=True,
        max_redirects=5,
        timeout=10.0,
        trust_env=False,
        headers=HEADERS,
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


def decode_bytes(raw, content_type=""):
    match = re.search(r"charset=([\w-]+)", content_type or "", re.I)
    for encoding in (match.group(1) if match else None, "utf-8"):
        if not encoding:
            continue
        try:
            return raw.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            pass
    return raw.decode("utf-8", "replace")


async def read_limited_bytes(response, max_bytes=MAX_PAGE_BYTES):
    buffer = bytearray()
    truncated = False
    async for chunk in response.aiter_bytes():
        if len(buffer) + len(chunk) > max_bytes:
            buffer.extend(chunk[: max_bytes - len(buffer)])
            truncated = True
            break
        buffer.extend(chunk)
    return bytes(buffer), truncated


async def read_limited(response, max_bytes=MAX_PAGE_BYTES):
    raw, truncated = await read_limited_bytes(response, max_bytes)
    return decode_bytes(raw, response.headers.get("content-type", "")), truncated


async def fetch_text(client, url, max_bytes=MAX_PAGE_BYTES):
    try:
        async with client.stream("GET", url) as response:
            text, truncated = await read_limited(response, max_bytes)
            return response.status_code, text, truncated
    except httpx.TooManyRedirects as error:
        raise EngineError("blocked", "Too many redirects.") from error
    except (httpx.HTTPError, ValueError) as error:
        raise EngineError("blocked", "Could not fetch the page.") from error


def _looks_pdf(url, content_type, raw):
    kind = (content_type or "").lower()
    if "html" in kind:
        return False
    if raw[:1024].lstrip().startswith(b"%PDF-"):
        return True
    if "pdf" in kind:
        return True
    if urlsplit(url).path.lower().endswith(".pdf") and not raw.lstrip().startswith(b"<"):
        return True
    return False


async def fetch_document(client, url):
    try:
        async with client.stream("GET", url) as response:
            content_type = response.headers.get("content-type", "")
            pdf_hint = "pdf" in content_type.lower() or urlsplit(url).path.lower().endswith(".pdf")
            limit = MAX_PDF_BYTES if pdf_hint else MAX_PAGE_BYTES
            raw, truncated = await read_limited_bytes(response, limit)
            if _looks_pdf(url, content_type, raw):
                return response.status_code, "pdf", raw, truncated
            return response.status_code, "html", decode_bytes(raw, content_type), truncated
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
        forms = soup_of(text).find_all("form")
        password_input = lambda form: form.find("input", attrs={"type": re.compile(r"^password$", re.I)})
        form = next((item for item in forms if password_input(item)), None) or (forms[0] if forms else None)
        if not form:
            return
        action = form.get("action") or urlsplit(login_url).path
        post_url = urljoin(login_url, action)
        if origin_of(post_url) != page_origin:
            return
        fields = {}
        text_fields = []
        has_username = False
        has_password = False
        for input_tag in form.find_all("input"):
            name = input_tag.get("name")
            if not name:
                continue
            input_type = (input_tag.get("type") or "text").lower()
            if input_type == "hidden":
                fields[name] = input_tag.get("value") or ""
            elif input_type == "password":
                fields[name] = account.get("password") or ""
                has_password = True
            elif input_type in ("checkbox", "radio", "submit", "button", "file", "image"):
                continue
            else:
                text_fields.append(name)
                if re.search(r"user|email|login|name", name, re.I) or input_type == "email":
                    fields[name] = account.get("username") or ""
                    has_username = True
        if text_fields and not has_username:
            fields[text_fields[0]] = account.get("username") or ""
        if not has_password and account.get("password"):
            fields["password"] = account["password"]
        headers = {"referer": login_url, "origin": page_origin}
        async with client.stream("POST", post_url, data=fields, headers=headers) as response:
            await read_limited(response)
            if not (200 <= response.status_code < 400):
                return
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
        status, kind, payload, truncated = await fetch_document(client, url)
        page_error(status)
        if kind == "html" and (urlsplit(url).hostname or "").lower().endswith("case.law"):
            try:
                payload = case_json_html(json.loads(payload)) or payload
            except (ValueError, TypeError):
                pass
        if kind == "html" and (account.get("username") or account.get("password")) and needs_login(payload):
            await login(client, url, account)
            for _ in range(2):
                try:
                    retry_status, retry_kind, retry_payload, retry_truncated = await fetch_document(client, url)
                except EngineError:
                    break
                if 200 <= retry_status < 300 and (retry_kind != "html" or not needs_login(retry_payload)):
                    kind, payload, truncated = retry_kind, retry_payload, retry_truncated
                    break
        return kind, payload, truncated


def cache_key(url, account):
    if not account:
        return url
    digest = hashlib.sha256(json.dumps(account, sort_keys=True, default=str).encode("utf-8")).hexdigest()
    return f"{url}#{digest}"


def _markdown_cells(line):
    text = line.strip()
    if "|" not in text:
        return None
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|"):
        text = text[:-1]
    return [cell.strip() for cell in text.split("|")]


def _markdown_separator(line):
    cells = _markdown_cells(line)
    return bool(cells) and all(re.fullmatch(r":?-{1,}:?", cell) for cell in cells)


def markdown_html(markdown):
    raw_lines = markdown.splitlines()
    lines = []
    index = 0
    while index < len(raw_lines):
        text = raw_lines[index].strip()
        if not text:
            index += 1
            continue
        heading = re.match(r"^(#{1,6})\s+(.*)", text)
        if heading:
            level = len(heading.group(1))
            lines.append(f"<h{level}>{escape(heading.group(2))}</h{level}>")
            index += 1
            continue
        if (
            _markdown_cells(text) is not None
            and index + 1 < len(raw_lines)
            and _markdown_separator(raw_lines[index + 1])
        ):
            headers = _markdown_cells(text) or []
            index += 2
            rows = []
            while index < len(raw_lines):
                cells = _markdown_cells(raw_lines[index])
                if cells is None or not raw_lines[index].strip():
                    break
                rows.append(cells)
                index += 1
            parts = ["<table><thead><tr>"]
            parts.extend(f"<th>{escape(cell)}</th>" for cell in headers)
            parts.append("</tr></thead><tbody>")
            for row in rows:
                cells = (row + [""] * len(headers))[: len(headers)]
                parts.append("<tr>" + "".join(f"<td>{escape(cell)}</td>" for cell in cells) + "</tr>")
            parts.append("</tbody></table>")
            lines.append("".join(parts))
            continue
        lines.append(f"<p>{escape(text)}</p>")
        index += 1
    return "<main>" + "".join(lines) + "</main>"


FRESHNESS_QUERY_RE = re.compile(
    r"\b(?:latest|newest|current|currently|today|now|as of|fresh|recent|live)\b",
    re.I,
)


def _freshness_sensitive(query):
    return bool(query and FRESHNESS_QUERY_RE.search(query))


def _is_js_shell(page):
    if not page.get("slices") or all(not item["content"].strip() for item in page["slices"]):
        return True
    return any(
        warning.get("code") == "partial" and "JavaScript shell" in warning.get("detail", "")
        for warning in page.get("warnings", [])
    )


async def _fallback_page(url, query):
    fresh = _freshness_sensitive(query)
    meta = await exa_contents_meta(url, max_age_hours=0 if fresh else None)
    markdown = meta.get("text") or ""
    if not markdown:
        return None
    page = inspect_page(markdown_html(markdown))
    warnings = [
        warning for warning in page["warnings"]
        if not (warning.get("code") == "login_required")
    ]
    warnings.append({"code": "access_fallback", "detail": "Direct fetch was blocked or returned little readable content; content came from Exa's rendered-page fallback."})
    if fresh and meta.get("source") == "cached":
        warnings.append({"code": "stale_cache", "detail": "The fallback content came from a cache and may not reflect the latest page."})
    page["warnings"] = warnings
    return page


async def get_page(url, account, query=None):
    key = cache_key(url, account)
    if key in cache:
        return cache[key]
    fallback_reason = None
    try:
        kind, payload, truncated = await fetch_page(url, account)
    except EngineError as error:
        if error.code != "blocked":
            raise
        fallback_reason = "blocked"
        page = await _fallback_page(url, query)
        if page is None:
            raise
    else:
        if kind == "pdf":
            page = inspect_pdf(payload, truncated)
        else:
            page = inspect_page(payload, truncated)
            login_required = any(warning.get("code") == "login_required" for warning in page["warnings"])
            credentials = isinstance(account, dict) and bool(account.get("username") or account.get("password"))
            if _is_js_shell(page):
                fallback_reason = "js_shell"
            elif login_required and credentials:
                fallback_reason = "login_required"
            if fallback_reason:
                fallback = await _fallback_page(url, query)
                if fallback is not None:
                    page = fallback
    if fallback_reason and not any(warning.get("code") == "access_fallback" for warning in page["warnings"]):
        # Keep the original thin/login page when Exa has nothing useful, but record that fallback was attempted.
        page["warnings"].append({"code": "access_fallback_failed", "detail": "Exa fallback returned no usable content; showing the directly fetched page."})
    cache[key] = page
    return page
