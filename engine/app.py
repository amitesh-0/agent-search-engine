import json
import os
import re
import sys
import time
import traceback
from copy import deepcopy
from datetime import datetime, timezone

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from .config import BASE_DIR, EngineError
from .contract import normalize_warnings
from .extract import order_slices_by_query, query_warnings
from .fetch import get_page
from .find import run_find
from .models import FindBody, InspectBody, OpenBody
from .resolved import case_html, sec_table_html

DEBUG_REQUESTS = os.environ.get("DEBUG_REQUESTS") == "1"


def redact(value):
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, dict):
        return {
            key: "[redacted]" if re.match(r"^(account|password|cookie)$", str(key), re.I) else redact(item)
            for key, item in value.items()
        }
    return value


def debug_log(entry):
    if not DEBUG_REQUESTS:
        return
    try:
        timestamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        with (BASE_DIR / ".scratch/practice-calls.jsonl").open("a", encoding="utf-8") as file:
            file.write(json.dumps({"at": timestamp, **entry}, ensure_ascii=False) + "\n")
    except Exception as error:
        print(f"debug log failed: {error}", file=sys.stderr)


def send_error(code, message):
    return {"error": {"code": code, "message": message}}


async def parse_body(request, model):
    raw = await request.body()
    if len(raw) > 128 * 1024:
        raise EngineError("unsupported", "Request body is too large.")
    try:
        body = model.model_validate_json(raw)
    except ValidationError as error:
        raise EngineError("unsupported", "Request body does not match the agent-search/1 schema.") from error
    debug_log({"event": "request", "path": request.url.path, "body": redact(body.model_dump())})
    return body


app = FastAPI()
app.router.redirect_slashes = False
app.mount("/fixtures", StaticFiles(directory=BASE_DIR / "fixtures"), name="fixtures")


@app.get("/resolved/sec")
async def resolved_sec(request: Request):
    html = await sec_table_html(request.query_params.get("q") or "")
    if not html:
        return JSONResponse(send_error("not_found", "No SEC balance-sheet facts for that query."), status_code=404)
    return HTMLResponse(html)


@app.get("/resolved/case")
async def resolved_case(request: Request):
    html = await case_html(request.query_params.get("q") or "")
    if not html:
        return JSONResponse(send_error("not_found", "No case opinion for that citation."), status_code=404)
    return HTMLResponse(html)


@app.post("/find")
async def find_endpoint(request: Request):
    started = time.monotonic()
    result = await run_find(await parse_body(request, FindBody))
    debug_log({"event": "response", "path": "/find", "ms": round((time.monotonic() - started) * 1000, 1), "results": len(result["results"])})
    return result


@app.post("/inspect")
async def inspect_endpoint(request: Request):
    started = time.monotonic()
    body = await parse_body(request, InspectBody)
    page = await get_page(body.url, body.account, body.query)
    slices = order_slices_by_query(deepcopy(page["slices"]), body.query)
    page["inspect_slices"] = slices
    warnings = normalize_warnings(page["warnings"] + [
        warning for warning in query_warnings(page, body.query, url=body.url)
        if warning not in page["warnings"]
    ])
    debug_log({"event": "response", "path": "/inspect", "ms": round((time.monotonic() - started) * 1000, 1), "outline": len(slices), "warnings": len(warnings)})
    return {"outline": [item["meta"] for item in slices], "warnings": warnings}


@app.post("/open")
async def open_endpoint(request: Request):
    started = time.monotonic()
    body = await parse_body(request, OpenBody)
    page = await get_page(body.url, body.account)

    slices = page.get("inspect_slices") or page["slices"]
    slice_item = next((item for item in slices if item["meta"]["slice_id"] == body.slice_id), None)
    if not slice_item:
        debug_log({"event": "response", "path": "/open", "ms": round((time.monotonic() - started) * 1000, 1), "error": "not_found"})
        return JSONResponse(send_error("not_found", "No such slice."), status_code=404)
    debug_log({"event": "response", "path": "/open", "ms": round((time.monotonic() - started) * 1000, 1), "bytes": len(slice_item["content"].encode("utf-8"))})
    return {
        "slice_id": slice_item["meta"]["slice_id"],
        "kind": slice_item["meta"]["kind"],
        "content": slice_item["content"],
        "date": page["date"],
        "warnings": normalize_warnings(page["warnings"]),
    }


@app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
async def fallback(path: str):
    return JSONResponse(send_error("unsupported", "Use POST /find, POST /inspect, or POST /open."), status_code=404)


@app.exception_handler(EngineError)
async def handle_engine_error(_request: Request, error: EngineError):
    known = ("unsupported", "blocked", "not_found", "internal")
    code = error.code if error.code in known else "internal"
    message = "Internal engine error." if code == "internal" else error.message or "Request failed."
    status = 500 if code == "internal" else 404 if code == "not_found" else 400
    return JSONResponse(send_error(code, message), status_code=status)


@app.exception_handler(Exception)
async def handle_unexpected_error(_request: Request, _error: Exception):
    traceback.print_exc()
    return JSONResponse(send_error("internal", "Internal engine error."), status_code=500)
