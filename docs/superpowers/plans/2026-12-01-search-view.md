# Search view (MCP Apps) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `reliquary_search` renders as an interactive, read-only card view in MCP Apps hosts.

**Architecture:** One static HTML file (`app/ui/search.html`) served as the MCP resource `ui://reliquary/search`; the Claude endpoint's `reliquary_search` links it through `_meta.ui.resourceUri`; the view fills itself from the tool result's existing `structuredContent` and calls `reliquary_fetch` / `reliquary_search` back through the host.

**Tech Stack:** Python 3.12 ASGI (hand-written MCP), vanilla JS/CSS, pytest.

**Spec:** `docs/superpowers/specs/2026-12-01-search-view-design.md`

## Global Constraints

- Extension `io.modelcontextprotocol/ui`, spec version `2026-01-26`, mime `text/html;profile=mcp-app`, URI `ui://reliquary/search`.
- No new dependency, no external script, style or font; record text rendered with `textContent` only.
- OpenAI endpoint tools and every tool's model-facing `content` unchanged.
- No write tool callable from the view.

## Review Focus

- A record whose title or text contains HTML (`<img onerror=...>`): shown as literal text, never parsed.
- No `RELIQUARY_PUBLIC_BASE_URL` set: CSP has no `resourceDomains`, images fall back to a link-less placeholder, no crash.
- An error result (`isError`, e.g. `rate_limited`, `backend_unavailable`): the view shows the error text instead of an empty list.
- A host that never sends `tool-input`/`tool-result` (or sends result before initialized): the view shows a waiting state, does not throw.
- `nextCursor` null / zero results: no "More" button, an empty-state line.

---

### Task 1: Server side

**Files:**
- Modify: `app/server.py` (`mcp_resources`, `read_resource`, `mcp_tools_for` Claude branch; new constants near `MCP_PROTOCOL_VERSION`)
- Create: `app/ui/search.html` (placeholder skeleton; Task 2 fills it)
- Test: `tests/test_search_view.py`; adjust `tests/test_mcp_surface.py::test_resource_uris_all_reliquary_scheme` to allow exactly `ui://reliquary/search`.

**Interfaces:**
- Produces: `SEARCH_VIEW_URI = "ui://reliquary/search"`, `MCP_APP_MIME = "text/html;profile=mcp-app"`; `read_resource(SEARCH_VIEW_URI)` → `{"contents":[{"uri","mimeType","text","_meta":{"ui":{"prefersBorder":True, "csp":{...}}}}]}`.

- [ ] Tests (fail first): `test_search_tool_links_view` (Claude `reliquary_search` has `_meta.ui.resourceUri == SEARCH_VIEW_URI`, `visibility == ["model","app"]`); `test_fetch_tool_app_visible`; `test_openai_tools_have_no_ui_meta`; `test_write_tools_not_app_visible` (no write tool carries `"app"`); `test_view_resource_listed_and_read` (mime, html contains `ui/initialize`); `test_view_csp_uses_public_origin` (`https://r.example/sub` → `resourceDomains == ["https://r.example"]`); `test_view_csp_without_base_url` (no `csp.resourceDomains`); `test_view_resource_via_http` (JSON-RPC `resources/read` through `handle_mcp`).
- [ ] Implement; read the HTML once at first use (cached), from `Path(__file__).parent / "ui" / "search.html"`.
- [ ] `pytest -q` green; commit.

### Task 2: The view

**Files:**
- Modify: `app/ui/search.html`
- Create: `tests/ui/harness.html` (local host stand-in: iframes the view, answers `ui/initialize`, posts canned `tool-input`/`tool-result`, answers `tools/call` with canned fetch/search results)
- Test: `tests/test_search_view.py` (static checks: no `innerHTML` with record data, no external `src=`/`href=` http URLs, posts `ui/notifications/initialized`)

- [ ] Static checks first; then the view: cards (title, `domain › hall › room › topic` chips, score, preview, image if `metadata.blob_ref` and url is http(s)), click → `tools/call reliquary_fetch {id: fetch_id||id}` expands full text, chip → `tools/call reliquary_search {query, domain}`, More → same args + `cursor`; error and empty states; `size-changed` via ResizeObserver; theme from `hostContext.styles.variables` + `theme`.
- [ ] Check in the browser pane with the harness (light, dark, XSS record, error, empty); commit.

### Task 3: Release

- [ ] Version 0.5.3 in `pyproject.toml`, `MCP_SERVER_VERSION`, `uv.lock`; README line on the view; CHANGELOG if present.
- [ ] Full validation list from `PROJECT.md`; `docker build`; check the image contains `app/ui/search.html`.
- [ ] Codex review; fix; merge to `main`; push; CI publishes the image; re-pin the digest in the deploy directory's `docker-compose.yml`; recreate `app` only; smoke `resources/read` and a search over the tunnel.
