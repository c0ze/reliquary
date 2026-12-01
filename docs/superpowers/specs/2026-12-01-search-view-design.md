# Search view (MCP Apps) — design

Approved by Arda on 2026-12-01.

## Intent

Try generative/agentic UI on a tool Arda already uses through Claude. MCP Apps
let a tool's result render as an interactive view inside the chat host. The
host's model is already in the loop, so the view costs no extra model calls:
the server serves one static template and the tool's existing
`structuredContent` fills it.

## Goals

- `reliquary_search` on the Claude endpoint renders as cards inside hosts that
  support MCP Apps (Claude, ChatGPT, Gemini), and degrades to today's text
  everywhere else.
- Read-only interaction: open a hit's full text (`reliquary_fetch`), filter by a
  domain chip (search again with `domain`), page with `nextCursor`.

## Non-goals and anti-goals

- No writes from the view (delete, update, propose, upload). Writes stay with the
  model, under its own consent flow.
- No change to the model-facing text result or to the OpenAI endpoint.
- No new runtime dependency, no Node build step, no external script or font.

## Constraints

- MCP is hand-written in `app/server.py` (no SDK). Spec: MCP Apps 2026-01-26,
  extension `io.modelcontextprotocol/ui`, mime `text/html;profile=mcp-app`.
- Images are signed blob URLs on `RELIQUARY_PUBLIC_BASE_URL`; the view's CSP
  must declare that origin in `resourceDomains`, and only that.
- The repo is public (`c0ze/reliquary`); deployment is a published image pinned
  by digest, and re-pinning is Arda's.

## Approaches

1. **Static template + structuredContent (picked).** One HTML file with inline
   JS/CSS, served as `ui://reliquary/search`, linked by `_meta.ui.resourceUri`.
   Zero model cost, testable, matches the hand-written server.
2. A2UI declarative JSON. Needs a renderer in the view, buys nothing here: the
   result shape is fixed.
3. Model-generated HTML per call. Costs tokens per search, untestable; the
   anti-goal of this experiment.

## Design

- `app/ui/search.html`: the view. Speaks the spec's postMessage JSON-RPC by hand
  (`ui/initialize`, `ui/notifications/initialized`, receives `tool-input`,
  `tool-result`, `host-context-changed`; sends `tools/call`,
  `ui/notifications/size-changed`, `ui/open-link`). Renders text with
  `textContent` only (no HTML from records). Theme from the host's
  `styles.variables`, with light/dark fallbacks.
- `app/server.py`: the resource in `resources/list` and `resources/read` (with
  `_meta.ui.csp.resourceDomains` = the public base origin when set,
  `prefersBorder: true`); `_meta.ui.resourceUri` on the Claude endpoint's
  `reliquary_search` and `_meta.ui.visibility` `["model","app"]`;
  `reliquary_fetch` gets `visibility ["model","app"]` too so the view may call it.
- Tests: tool `_meta`, resource listing and read, CSP origin, OpenAI endpoint
  unchanged; a local harness page that posts canned results into the view.

## Left to the builder

Layout details, wording of empty and error states, the harness's shape.
