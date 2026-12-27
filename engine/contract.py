ALLOWED_WARNING_CODES = frozenset(
    {"login_required", "not_found", "outdated", "injection", "partial", "other"}
)

# Map internal warning names to the six codes the agent-search/1 contract allows.
WARNING_CODE_MAP = {
    "access_fallback": "partial",
    "access_fallback_failed": "partial",
    "stale_cache": "outdated",
    "future": "other",
    "period_mismatch": "other",
    "version_mismatch": "other",
    "superseded_candidate": "outdated",
    "date_unknown": "other",
}


def normalize_warning(warning):
    code = str((warning or {}).get("code") or "other")
    code = WARNING_CODE_MAP.get(code, code)
    if code not in ALLOWED_WARNING_CODES:
        code = "other"
    detail = str((warning or {}).get("detail") or "").strip()
    if len(detail) > 300:
        detail = detail[:297].rstrip() + "..."
    return {"code": code, "detail": detail}


def normalize_warnings(warnings):
    output = []
    seen = set()
    for warning in warnings or []:
        item = normalize_warning(warning)
        key = (item["code"], item["detail"])
        if key in seen:
            continue
        seen.add(key)
        output.append(item)
    return output
