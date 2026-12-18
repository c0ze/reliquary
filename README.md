<p align="center">
  <img src="app/assets/icon-256.png" alt="Reliquary" width="168" height="168">
</p>

<h1 align="center">Reliquary</h1>

<p align="center">
  <strong>A personal memory server for AIs.</strong><br>
  <a href="https://github.com/mem0ai/mem0">Mem0</a> + <a href="https://qdrant.tech">Qdrant</a>
  behind the <strong>Model Context Protocol</strong> — so any Claude, ChatGPT or Gemini
  session can search and store your long-term memories.
</p>

<p align="center">
  <img alt="License: MIT" src="https://img.shields.io/badge/License-MIT-E3B341.svg">
  <img alt="Docker" src="https://img.shields.io/badge/Docker-coze%2Freliquary-2496ED?logo=docker&logoColor=white">
  <img alt="MCP" src="https://img.shields.io/badge/MCP-Streamable_HTTP-6E56CF">
  <img alt="Python 3.12+" src="https://img.shields.io/badge/Python-3.12+-3776AB?logo=python&logoColor=white">
  <img alt="No GPU required" src="https://img.shields.io/badge/GPU-not_required-2EA043">
</p>

- **Semantic recall** over your own corpus (vector search), with optional
  domain/hall/room/topic **routing** — or explicit `domain`/`hall`/`room`/`topic`
  filters — plus query-time reranking, recency bias, and duplicate suppression
  for sharper retrieval.
- **Three MCP endpoints:** a full one for the Claude.ai connector, and lean,
  deep-research-shaped ones for ChatGPT and Gemini — all read+write, gated by
  token scope.
- **OAuth 2.1 shim** (PKCE, dynamic client registration, revocable
  resource-scoped tokens) so the Claude.ai and Gemini connectors can authenticate.
- **No GPU, no chat LLM** required for retrieval — just an embedding model and a
  vector store. Runs on a small CPU box.

> Reliquary is the serving engine. Building a corpus from your own notes/exports
> is left to you — it ingests any JSONL of `{"id", "text", "metadata"}` records.

📖 **Full guide:** [`docs/GUIDE.md`](docs/GUIDE.md) (also on the
[project wiki](https://github.com/c0ze/reliquary/wiki)) covers architecture,
ingestion (with an Obsidian example), embedder choices (Ollama / LM Studio /
external APIs), auth, and external-access options (Cloudflare Tunnel / Tailscale
/ ngrok).

## Hardening

For a publicly reachable deployment see [`docs/INGRESS.md`](docs/INGRESS.md)
for a reverse-proxy allowlist (Caddy + nginx examples) that blocks internal
routes (`/status`, `/metrics`, `/v1/*`) from the public internet. It allows
`/blobs/*` so signed image links and search-view images work; drop it to keep
blobs private.

**Opt-in operational guardrails** (all default off — no behavior change unless
explicitly configured):

| Environment variable | Purpose |
|---|---|
| `RELIQUARY_AUDIT_LOG` | Append-only JSONL log of every successful write (add/update/delete). Path to file (created `0600`); unset = disabled. |
| `RELIQUARY_RATE_LIMIT_WRITES` | Max write tool calls per credential per minute (`0` = unlimited). A credential is an OAuth grant (refreshed tokens share its budget), a static token's label, or an endpoint's master token. |
| `RELIQUARY_RATE_LIMIT_SEARCHES` | Max search/fetch calls per credential per minute (`0` = unlimited). |
| `RELIQUARY_METRICS_PUBLIC` | Set to `true` to expose `GET /metrics` without auth. Default `false` = requires the Claude bearer token. |
| `RELIQUARY_RETRIEVAL_STATS_PATH` | Path for an append-only JSONL retrieval-event log (one entry per search hit / fetch). Unset = disabled. Feeds `python app/lint.py` archive/compile proposals. |

`GET /metrics` emits Prometheus text format with per-tool call counters (names
that are not tools of the endpoint count as `tool="unknown"`), rate-limit rejection counts, process uptime, and (when the vector store supports
it) an approximate memory count gauge.

## Quick start (Docker)

```bash
cp .env.example .env                  # set RELIQUARY_CLAUDE_MCP_TOKEN etc.
cp config.example.yaml config.yaml    # point at the qdrant + embedder services
mkdir -p data/blobs data/compiled data/state corpus
sudo chown -R 100:101 data            # the app runs as uid 100, gid 101
docker compose up -d
curl -s http://127.0.0.1:8787/healthz
```

The `chown` matters on Linux: Docker creates a missing bind-mount directory as
root, the app cannot write it, fails its startup write probe and restarts in a
loop. (Named volumes avoid this; see the guide.)

Three services come up: **qdrant** (vector store), **embedder** (Ollama serving
the multilingual 768-dim `nomic-embed-text` on CPU; a one-shot `embedder-pull`
fetches the model on first boot), and **app** (this server: MCP + OAuth + the
Mem0 client). Publish `:8787` only behind a TLS terminator — a
[Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/),
Caddy, or Traefik.

> **Embedder:** the compose default is Ollama + `nomic-embed-text` (mem0 talks to
> it via Ollama's OpenAI-compatible `/v1/embeddings`). To use a different model
> or an external embeddings API, edit the `embedder` block in `config.yaml` and
> keep `embedding_model_dims` in sync with the model. Changing the embedder
> changes the vector space — re-ingest your corpus afterwards.

> **Native hybrid search (opt-in):** mem0 can BM25-re-rank Qdrant's dense
> results server-side instead of relying only on cosine similarity. Enable it
> with `pip install -r requirements-hybrid.txt` (adds `fastembed`), point
> `config.yaml` at a **fresh** collection so mem0 creates its `bm25` sparse
> slot, and reindex your corpus. Toggle with `RELIQUARY_NATIVE_HYBRID`
> (`auto`/`on`/`off`); confirm it's live via `"search_mode": "hybrid"` on
> `GET /status`. Reliquary still runs its exact-identifier lexical fallback
> as a safety net either way. Full steps in
> [`docs/GUIDE.md`](docs/GUIDE.md#native-hybrid-search).

## Upgrading to v0.3.0 (breaking)

v0.3.0 renames Reliquary's own surface: Claude-endpoint tool names (old `mem0_*` prefix → `reliquary_*`),
resource URIs (old scheme → `reliquary://`), and env vars (old prefix → `RELIQUARY_`).

**What you need to do:**
1. Rename your `.env` variables to the `RELIQUARY_` prefix (e.g. `RELIQUARY_CLAUDE_MCP_TOKEN`).
   The server logs a warning naming every stale legacy var still set, so it's easy to spot stragglers.
2. Reconnect the Claude.ai connector once so it re-reads the updated tool list.
3. No data migration — your vectors and compiled pages are untouched.

A follow-up pass finished the job on the parts v0.3.0 left behind: the MCP **tool
descriptions** agents actually read ("the local Mem0 store" → "the local Reliquary store"),
the `--writeback` / `--user-id` / `--no-chat-upstream` CLI help, the status response text, and the
`Mem0ChatProxy` class (now `ReliquaryChatProxy`). Descriptions and help text only — no tool
names, endpoints, env vars or behaviour changed.

What deliberately still says Mem0 is the **upstream library**, because that is what it is:
the [mem0ai/mem0](https://github.com/mem0ai/mem0) dependency, its `~/.mem0/config.yaml`
config format, its `user_id` filter semantics, its server-side BM25 hybrid search, and the
internal comments explaining how Reliquary drives it. The `LEGACY_ENV_RENAMES` table also
keeps the old `MEM0_*` names on purpose — it is what warns you that a stale var is being
ignored, so removing it would make the rename *less* enforced, not more.

## MCP endpoints & tools

| Endpoint | For | Auth | Tools |
|----------|-----|------|-------|
| `POST /claude/mcp` | Claude.ai Custom Connector | Bearer or OAuth | `reliquary_capabilities`, `reliquary_status`, `reliquary_search`, `reliquary_fetch`, `reliquary_add_memory`, `reliquary_update`, `reliquary_delete`, `reliquary_propose_update`, `reliquary_compile_page`, `reliquary_delete_page`, `reliquary_list_pages`, `reliquary_page_history`, `reliquary_list_domains`, `reliquary_add_image`, `reliquary_fetch_image`, `reliquary_delete_image`, `reliquary_create_image_upload`, `reliquary_commit_image_upload` |
| `POST /openai/mcp` | ChatGPT / OpenAI-compatible | Bearer or OAuth | `capabilities`, `search`, `fetch`, `fetch_image`, `list_domains` (lean snippet shape); write tools `add_memory`, `update`, `delete`, `add_image`, `delete_image`, `propose_update`, and the image-upload flow — same write capability as the Claude endpoint, gated by token scope |
| `POST /gemini/mcp` | Gemini (Connected Apps, custom MCP app) | OAuth or Bearer | the same lean tools as `/openai/mcp`; every result also carries its data as JSON text (Gemini ignores `structuredContent`), no `outputSchema`, and the initialize result includes server `instructions` |

**Search view (MCP Apps).** In hosts that support the MCP Apps extension
(`io.modelcontextprotocol/ui`), `reliquary_search` on the Claude endpoint renders as
an interactive card view (`ui://reliquary/search`, `app/ui/search.html`): open a hit's
full text, filter by a domain chip, page with More. The view is static (no model
call of its own) and read-only: it may call only `reliquary_search` and
`reliquary_fetch`; every other tool is marked `visibility: ["model"]`. Images load
from `RELIQUARY_PUBLIC_BASE_URL`'s origin, which the view's CSP declares. Other
clients see the same text result as before. `tests/ui/harness.html` is a stand-in
host for working on the view in a browser.

**Binary blobs.** `reliquary_add_image` stores a file (base64) plus a searchable caption;
it returns a `blob_id`, a `memory_id`, and a signed `url`. Find images later with
`reliquary_search` on the caption or `reliquary_fetch_image` by `blob_id`; `reliquary_delete_image` removes
the caption memory and ref-counted blob. Files live under `BLOB_HOST_DIR` on the
host (default `./data/blobs`) so you can browse and back them up. `GET /blobs/{id}`
serves bytes to anyone holding a valid signed URL or the Claude bearer.

**Compilation layer.** Beyond raw recall, Reliquary maintains an optional
**compiled synthesis layer** — a versioned, domain-neutral set of markdown pages
that sit above the raw corpus so memory compounds over time. The agent authors a
page with `reliquary_compile_page` (Reliquary never generates prose); it is stored as a
revision in the blob store, indexed into a **separate Qdrant collection**, and
cited back to its source memories via `derived_from`. Search then leads with a
relevant *current* synthesis and surfaces raw memories as its evidence. New raw
writes flag dependent pages `stale` (a queued suggestion, never an auto-rewrite);
a page without `derived_from` depends on writes with its domain and topic, in
any spelling an older version stored (`Work Notes` = `work-notes`, `g-nl-k` =
`günlük`).
Inspect pages with `reliquary_list_pages` / `reliquary_page_history` (the latter
reports per-revision timestamp + status), archive a page by re-filing it with
`status=archived`, or permanently remove one with `reliquary_delete_page`. A re-file
that omits `title`, `derived_from` or `supersedes` keeps the page's current values
(pass an empty list to clear one). A new page's slug may not reuse an imported
record id or a live memory id (`slug_conflict`) and is at most 120 characters. Read the
`reliquary://schema`, `reliquary://recent`, `reliquary://needs-review`, and
`reliquary://domain/<d>/index` resources. It is on by default; set
`RELIQUARY_COMPILED_COLLECTION=` (empty) to disable (an empty layer is a query-time
no-op). Two cron-friendly CLIs support it: `python app/lint.py` proposes refreshes
(never applies them) — with `RELIQUARY_RETRIEVAL_STATS_PATH` set, it also proposes
archive candidates (imported records never retrieved) and compile candidates (hot
topics with no synthesis page); it also lists current pages with no index record
(`unindexed_pages`) and blobs nothing references (`orphan_blobs`; pass
`--state-dir` so pending uploads are not counted) — and `python app/export_vault.py --out vault/`
exports pages to an Obsidian-style vault (a re-run removes the files it wrote
earlier for pages since deleted or moved to another domain, tracked in
`.reliquary-export.json`; other files in the vault are left alone). See [`docs/GUIDE.md`](docs/GUIDE.md#compilation-layer).

**Project context & governance.** Reliquary is a generic personal-memory tool by
default, but a coding agent can opt into light, *soft* project-awareness. Pass a
`context` object (`{client, cwd, git_root, repo}`) in a `search` call — or set the
`X-Reliquary-Repo` / `X-Reliquary-Git-Root` headers — and Reliquary biases results
toward that repo's memory (room match) and dev-domain memory, with **no change** when
context is absent. Call `reliquary_capabilities` (`capabilities` on the lean endpoint)
first for orientation. Imported corpus records stay read-only; to correct one,
`reliquary_propose_update` files a linked `kind=correction` record (the import is never
mutated), and rejection messages point you there. `reliquary://sources` reports
provenance — where each memory came from. All of it is opt-in and soft: no session
gating, no hard write-blocks.

Also: `GET /healthz` (minimal, public), `GET /status` and `GET /reliquary/search?q=...`
(both **require the Claude bearer** — they return config/taxonomy and raw
memories respectively), and the OAuth 2.1 discovery/authorize/token/revoke routes
under `/.well-known/*` and `/oauth/*`.

### Connecting Claude.ai

Add a Custom Connector pointing at `https://your-host/claude/mcp`. Claude runs
the OAuth flow; you authorize once by pasting your `RELIQUARY_CLAUDE_MCP_TOKEN` into
the `/oauth/authorize` page, and the connector receives a derived, revocable
access token (not the master) **plus a refresh token**, so it renews silently
instead of re-authorizing. After it registers, pin `RELIQUARY_OAUTH_CLIENT_ID` and set
`RELIQUARY_OAUTH_ALLOW_REGISTRATION=false`. The Docker Compose stack persists tokens
across restarts by default (host dir `./data/state`, override with `STATE_HOST_DIR`);
if you're running outside Docker, **set `RELIQUARY_STATE_DIR`** yourself — without it,
every restart (e.g. a deploy) signs the connector out.

### Connecting ChatGPT

Add an MCP server at `https://your-host/openai/mcp` with **API key** auth
(`Bearer` scheme) using `RELIQUARY_OPENAI_MCP_TOKEN`, or connect via OAuth. A
valid token is always required, and a write-scoped token gets the same write
tools as the Claude endpoint.

### Connecting Gemini

In [gemini.google.com](https://gemini.google.com) open **Settings > Connected
Apps > Add a custom app** and enter `https://your-host/gemini/mcp`. Gemini
registers itself (dynamic client registration) and opens Reliquary's consent
page, where you paste your `RELIQUARY_CLAUDE_MCP_TOKEN`. If registration is
disabled (`RELIQUARY_OAUTH_ALLOW_REGISTRATION=false`), open **Advanced
features** and enter your `RELIQUARY_OAUTH_CLIENT_ID` value as the client id (no
secret). Google keeps the first refresh token it receives, so Reliquary does
not rotate refresh tokens issued to Google's redirect hosts.

At the time of writing Google limits custom apps to signed-in users aged 18+ in
the US, on a personal Google account with Gemini Apps activity (History) on,
using Gemini in English, and they are added from the web app. Gemini asks you to
confirm before it calls a write tool.

## Configuration

Behaviour is driven by env vars (see [.env.example](.env.example)) and a Mem0
config file (see [config.example.yaml](config.example.yaml)). Highlights:

| Variable | Purpose |
|----------|---------|
| `RELIQUARY_CLAUDE_MCP_TOKEN` | bearer for `/claude/mcp` (required for write + OAuth) |
| `RELIQUARY_OPENAI_MCP_TOKEN` | bearer for `/openai/mcp` (OAuth also works; required for any access, write-capable by scope) |
| `RELIQUARY_GEMINI_MCP_TOKEN` | optional bearer for `/gemini/mcp` (Gemini itself connects with OAuth) |
| `RELIQUARY_OAUTH_CLIENT_ID` / `RELIQUARY_OAUTH_ALLOW_REGISTRATION` | lock the OAuth shim to one known client |
| `RELIQUARY_STATE_DIR` | dir that persists OAuth tokens + MCP sessions across restarts; Docker Compose defaults it to `/data/state` (override the host side with `STATE_HOST_DIR`) — set explicitly only when running outside Docker |
| `RELIQUARY_OAUTH_ACCESS_TOKEN_TTL` / `RELIQUARY_OAUTH_REFRESH_TOKEN_TTL` | access-token lifetime (default 5 days) / refresh-token lifetime (default `0` = non-expiring) |
| `RELIQUARY_DATASET_PATH` | curated JSONL enabling taxonomy routing + `fetch` bootstrap docs |
| `RELIQUARY_BLOB_SIGNING_KEY` | HMAC key for signed blob URLs; unset = random per-process (URLs break on restart) |
| `RELIQUARY_PUBLIC_BASE_URL` | optional prefix (e.g. `https://r.example.com`) prepended to blob + upload URLs; unset = relative paths |
| `RELIQUARY_USER_ID` | Mem0 user_id the server reads and writes (default `default`); `app/ingest.py` uses it too |
| `RELIQUARY_STATIC_TOKENS` | extra named bearers with their own scope: `label:scope:token;...` (scope `read` or `write`) |
| `RELIQUARY_IMAGE_URL_INGEST` | `add_image` may fetch a `source_url` server-side (default `true`; `false` disables) |
| `RELIQUARY_MEMORY_CONCURRENT_READS` | force concurrent (`true`) or serialized (`false`) reads; unset = auto |

[`.env.example`](.env.example) lists every variable the code reads. Run
`python app/server.py --help` for the full flag list.

## Security notes

- **Default-closed.** Every endpoint requires a valid token; there is no
  anonymous access. Write vs read is decided by the token's scope, identically
  for the Claude, OpenAI and Gemini endpoints. A scope is a space-separated word set.
  An OAuth grant is read-only when its scope contains a read word (`read`,
  `readonly`, `read_only`, `search`) and no `write`, so `read offline_access`
  is read-only; anything else (`write`, no scope, `mcp`, or only unrecognised
  words such as `openid`) keeps write, and the authorize page shows which one
  the client gets. Static tokens are stricter: only `write` (or the legacy
  `mcp` or an empty scope) grants write; an unrecognised scope such as `ro`,
  `rw` or `reader` is read-only and logged as a warning.
- **Request size limits.** `/oauth/*` bodies are capped at 64 KiB; MCP, `/v1/*`
  and `/reliquary/search` bodies at the base64 size of `RELIQUARY_BLOB_MAX_BYTES`
  plus 1 MiB (about 41 MiB by default, enough for an inline image at the blob
  limit). Larger bodies, or a larger `Content-Length`, get `413`. `/uploads/*`
  keeps its own `RELIQUARY_BLOB_MAX_BYTES` limit.
- **OAuth tokens are derived & revocable.** The connector gets a short-lived,
  resource-scoped access token (default 5 days) plus a **rotating refresh token**
  (non-expiring by default, with reuse detection) so it renews silently. Grants
  to Google's redirect hosts (`oauth-redirect*.googleusercontent.com`, Gemini)
  keep one non-rotating refresh token instead, as Google requires, and so have
  no reuse detection. The Docker
  Compose stack persists tokens across restarts by default (see `STATE_HOST_DIR`);
  outside Docker, set `RELIQUARY_STATE_DIR` yourself — without it, a restart signs
  connectors out. Revoking a *refresh* token via `/oauth/revoke` drops the whole
  rotation family; revoking an access token removes just that token. The state
  files store SHA-256 hashes of the tokens, never the tokens; files written by
  older versions are converted on first load. The conversion is one-way: a
  version before 0.5.2 cannot use converted files (it rejects every client's
  token), so copy `oauth_tokens.json` and `oauth_refresh_tokens.json` aside
  before upgrading if you might roll back, and restore them with the old image.
- **Mem0 telemetry is off.** Mem0 reports anonymous usage to PostHog unless
  `MEM0_TELEMETRY` is false; the image, the compose file and both CLIs default it
  to `false` (set `MEM0_TELEMETRY=true` to opt in).
- **Embedded vs server Qdrant.** Reads run concurrently only against a Qdrant
  *server*; an embedded on-disk store is auto-detected and serialized (it is not
  read-thread-safe).
- Publish only behind TLS, and prefer narrowing your reverse proxy to the
  `/claude/*`, `/openai/*`, `/gemini/*`, `/uploads/*`, `/oauth/*`, `/.well-known/*`, `/healthz`
  paths. (`/uploads/*` requires the same write bearer as the MCP endpoint that
  minted the slot — anonymous uploads are rejected with `401` before any bytes are
  read; the one-time slot id is also unguessable and short-lived.) Add `/blobs/*`
  if signed image links and search-view images should work outside your network
  (unsigned requests get `403`).

## Loading data

```bash
# JSONL: one {"id": "...", "text": "...", "metadata": {...}} per line.
python app/ingest.py path/to/corpus.jsonl --config config.yaml
```

Imports are incremental by default: re-running the same command skips
unchanged records and updates changed ones by their stable `id`, so it never
duplicates the corpus (`--no-incremental` adds blindly; use it only on an empty
collection). `--user-id` defaults to `RELIQUARY_USER_ID` or `default`, the
same as the server; records ingested under another id are invisible to it.
Restart the app after an ingest (`docker compose restart app`): it loads the
catalog once at startup, so until then `fetch` and routing see the old corpus.

`metadata.title` is used as the result title; `domain`/`hall`/`room`/`topic`
enable routing (stored as slugs, e.g. `Work Notes` → `work-notes`); a
`source_url` or `source_ref` that starts with `http://` or `https://` becomes
the document URL (anything else, such as a file path, stays provenance).
If records include `updated_at`, `created_at`, `timestamp`, or `date`
metadata, search uses it as a small recency tiebreaker after vector similarity
(Mem0 stamps its own dates with the import time, so the importer keeps yours
as `source_updated_at`/`source_created_at`).
The server also overfetches raw candidates and removes near-duplicate result
texts at query time so repeated facts from multiple sources do not crowd out
the result budget. Duplicate detection works on any script (Japanese and other
unspaced text is compared by character pairs), and a proposed correction is
never collapsed into the record it corrects. Search pages (`cursor` /
`nextCursor`) are slices of one ranking of up to 100 hits per route, so pages
neither repeat nor skip records.

Agent write-back is opt-in. `--writeback` stores successful chat turns in Mem0;
add `--writeback-path /path/to/Agent.md` (or `RELIQUARY_WRITEBACK_PATH`) to also
append those turns to a Markdown note, such as an Obsidian inbox.

Building the JSONL from your own notes is up to you.
[`examples/obsidian_to_jsonl.py`](examples/obsidian_to_jsonl.py) is a runnable
starting point that walks an Obsidian vault and derives the taxonomy from your
folder layout — see [`docs/GUIDE.md`](docs/GUIDE.md) for a full walkthrough.

## Development

```bash
pip install -r requirements.lock pytest   # the pinned set the image ships
python -m pytest -q
python -m compileall -q app
```

Python 3.12 is what CI and the image run, and the minimum `pyproject.toml`
declares. `requirements.txt` pins only the direct dependencies; install the lock
so the transitive ones don't float.

The `helpers` / `catalog` / `runtime` / `oauth` modules are dependency-light and
unit-tested without the Mem0/Qdrant stack.

## Built on

[Mem0](https://github.com/mem0ai/mem0) (memory layer), [Qdrant](https://qdrant.tech)
(vectors), and [Ollama](https://ollama.com) (embeddings). Licensed under
[MIT](LICENSE).
