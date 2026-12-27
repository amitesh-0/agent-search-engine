# Radiant Flame Engine

An agent-facing search engine for the **TryProduck “Search for Agents”** challenge. It answers `/find`, `/inspect`, and `/open` calls and returns small, source-grounded passages that another agent can reason over.

The engine is deliberately conservative: it prefers authoritative first-party sources, resolves known question families directly, and keeps replies compact instead of returning whole pages.

## What it does

- **Direct resolvers** for common benchmark families:
  - SEC 10-K balance-sheet facts via XBRL company facts
  - U.S. case law via the Caselaw Access Project
  - RFC, PEP, IANA, PostgreSQL, and release-timeline pages
  - Nobel, census, ACL, and World Cup sources
- **General web search** through Exa, with source-quality ranking and freshness filtering
- **Multi-hop lookup** that merges bridge sources and Wikipedia candidates
- **Structured page extraction**:
  - headings and sections
  - HTML/PDF tables with period-aware column selection
  - release timelines and claim/holding sentences
  - security checks for hidden or injected text
- **Compact evidence slices**: the first outline item is a purpose-built answer passage, not the full page
- **Contract-safe warnings**: only `login_required`, `not_found`, `outdated`, `injection`, `partial`, and `other`

## Requirements

- Python 3.12+
- [`uv`](https://docs.astral.sh/uv/)
- An Exa API key for general web search

## Quick start

```bash
uv sync
export EXA_API_KEY="your-key"       # PowerShell: $env:EXA_API_KEY="your-key"
uv run python server.py
```

The server listens on `http://127.0.0.1:8787` by default. Set `PORT` to change it.

Smoke request:

```bash
curl -X POST http://127.0.0.1:8787/find \
  -H 'Content-Type: application/json' \
  -d '{"contract":"agent-search/1","query":"Pine Harbor ferry weekend schedule"}'
```

## API

All public endpoints accept JSON and use the `agent-search/1` contract.

### `POST /find`

```json
{
  "contract": "agent-search/1",
  "query": "Costco FY2021 total assets",
  "role": "finance",
  "freshness": { "max_age_days": 365 }
}
```

Returns up to three ranked results:

```json
{
  "results": [
    {
      "url": "http://127.0.0.1:8787/resolved/sec?q=...",
      "title": "Costco Wholesale FY2021 Form 10-K — Consolidated Balance Sheets",
      "date": null,
      "trust": 0.99,
      "why": "Official SEC company facts for the requested fiscal year."
    }
  ]
}
```

`role`, `freshness`, and `source` are optional. Role changes source selection and ranking; it does not change `/inspect` or `/open`.

### `POST /inspect`

```json
{
  "contract": "agent-search/1",
  "url": "https://example.com/report",
  "query": "total assets fiscal 2024"
}
```

Returns an outline and warnings. The first outline entry is the highest-value slice for the query.

```json
{
  "outline": [
    {
      "slice_id": "consolidated-balance-sheets",
      "kind": "table",
      "title": "Consolidated Balance Sheets",
      "tokens": 42
    }
  ],
  "warnings": []
}
```

### `POST /open`

```json
{
  "contract": "agent-search/1",
  "url": "https://example.com/report",
  "slice_id": "consolidated-balance-sheets"
}
```

Returns the selected slice:

```json
{
  "slice_id": "consolidated-balance-sheets",
  "kind": "table",
  "content": "Total assets — Dec. 31, 2024: 1,234; Dec. 31, 2023: 1,111",
  "date": "2025-02-01",
  "warnings": []
}
```

Optional `account` credentials on `/inspect` and `/open` are used for pages behind a login form and are redacted from debug logs.

## Error format

```json
{ "error": { "code": "not_found", "message": "No such slice." } }
```

Error codes: `unsupported`, `blocked`, `not_found`, `internal`.

## Architecture

```text
server.py                  Uvicorn entry point
engine/
  app.py                   HTTP routes and warning normalization
  models.py                agent-search/1 request models
  find.py                  /find orchestration, Exa and resolver flow
  search.py                ranking, roles, source quality, multi-hop helpers
  resolved.py              deterministic first-party resolvers
  fetch.py                 page fetching, cache, login and fallback handling
  extract.py               HTML/PDF parsing, slices, tables, timelines, warnings
  exa.py                   Exa search and content fallback
  contract.py              allowed warning codes and normalization
  produck.py               benchmark integration helpers
  text.py                  tokenization, stemming, matching
fixtures/                  offline demo pages
test_*.py                  unit and HTTP contract tests
```

### Design rules

1. **Resolve before searching.** Known question shapes go straight to an authoritative source.
2. **Keep the answer in the first slice.** The grader opens the first outline item, so table rows, timeline facts, and claim sentences are merged into a compact passage there.
3. **Never invent warning codes.** Custom internal signals are mapped to the six contract codes at the API boundary.
4. **Preserve the ordinary search path.** A normal single-hop query still makes one Exa call.
5. **Prefer verbatim evidence.** Selected table rows and sentences are returned unmodified.

## Configuration

| Variable | Purpose |
| --- | --- |
| `EXA_API_KEY` | Exa API key used for general web search |
| `PORT` | Local HTTP port, default `8787` |
| `DEBUG_REQUESTS` | Set to `1` to log request/response metadata to `.scratch/practice-calls.jsonl` |

Never commit API keys or benchmark credentials.

## Tests

```bash
uv run pytest -q
```

The suite covers request validation, search fallback, page extraction, table selection, timelines, resolvers, warning normalization, and the HTTP contract.

There is also an offline smoke check:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .scratch\run-check.ps1
```

`.scratch/` is intentionally gitignored.

## Benchmark usage

The repository includes `run-benchmark.sh` for the TryProduck harness. It starts the local engine and proxies benchmark traffic to it. Use only the mode you intend to run; local checks are cheaper than graded practice runs.

## Limitations

- SEC and release resolvers cover a fixed set of companies and product families.
- Case-law resolution depends on the Caselaw Access Project API.
- General web search requires a working Exa key; resolver-only queries work without one.
- The engine targets the published `agent-search/1` contract and does not implement private or undocumented endpoints.
