# Reliquary

A personal **memory server for AIs** — [Mem0](https://github.com/mem0ai/mem0) +
[Qdrant](https://qdrant.tech) behind the **Model Context Protocol (MCP)**, so any
Claude or ChatGPT session can search and store your long-term memories.

This is the full guide (also published to the
[project wiki](https://github.com/c0ze/reliquary/wiki)). For the short version,
see the [README](../README.md).

## Contents

1. [What it does](#what-it-does)
2. [How it works](#how-it-works)
3. [What you need](#what-you-need)
4. [Setup](#setup)
5. [Configuration reference](#configuration-reference)
6. [Importing & ingesting data](#importing--ingesting-data)
7. [Example: ingesting an Obsidian vault](#example-ingesting-an-obsidian-vault)
8. [Authentication](#authentication)
9. [Embeddings & the tokenizer](#embeddings--the-tokenizer)
10. [Embedder alternatives (Ollama vs LM Studio vs external)](#embedder-alternatives)
11. [Native hybrid search](#native-hybrid-search)
12. [External access (Cloudflare / Tailscale / ngrok)](#external-access)
13. [Operations](#operations)
14. [Troubleshooting](#troubleshooting)
15. [Security notes](#security-notes)
16. [MCP transport notes](#mcp-transport-notes)

---

## What it does

Reliquary turns a pile of your own notes/exports into a **semantic memory** that
AI assistants can query and append to over MCP:

- **Semantic recall** — vector search over your corpus, returning the most
  relevant memories for a natural-language query.
- **Taxonomy routing** — optional `domain / hall / room / topic` metadata lets a
  query that mentions a known area (e.g. "infra", "pagan") get routed to a
  narrower pool *before* falling back to global search, which sharpens results.
- **Three MCP endpoints** — a full one shaped for the **Claude.ai** connector,
  and lean, deep-research-shaped ones for **ChatGPT** and **Gemini** — all
  read+write, gated by token scope.
- **OAuth 2.1 shim** — PKCE + dynamic client registration + revocable,
  resource-scoped tokens, so the Claude.ai Custom Connector can authenticate.
- **No GPU, no chat LLM required** for retrieval — just an embedding model and a
  vector store. Runs on a small CPU box.

> Reliquary is the **serving engine**. Building the corpus from your notes is up
> to you — it ingests any JSONL of `{"id", "text", "metadata"}` records. See
> [Importing & ingesting data](#importing--ingesting-data).

---

## How it works

### Components

```text
                 ┌────────────────────────────────────────────┐
   Claude.ai ───▶│  reliquary app  (ASGI / uvicorn)           │
   ChatGPT   ───▶│   • /claude/mcp   (full, read+write)       │
   Gemini    ───▶│   • /openai/mcp   (lean, read+write)       │
   curl      ───▶│   • /gemini/mcp   (lean, read+write)       │
                 │   • OAuth 2.1 shim, /healthz, /status       │
                 │   • brand assets: /favicon.ico, /icon*.png  │
                 └───────────────┬───────────────┬────────────┘
                                 │ Mem0 client   │ embeddings
                                 ▼               ▼
                         ┌──────────────┐  ┌──────────────────┐
                         │   Qdrant     │  │  Embedder        │
                         │ (vector DB)  │  │  (Ollama/LMStudio│
                         │              │  │   /external API) │
                         └──────────────┘  └──────────────────┘
```

The Docker Compose stack runs three services: **qdrant** (vector store),
**embedder** (Ollama serving a small embedding model on CPU), and **app** (this
server — MCP + OAuth + the Mem0 client). No chat LLM is involved in retrieval.

### A search request, end to end

1. The MCP client calls the `search` / `reliquary_search` tool with a query.
2. The app embeds the query via the embedder, and (if a dataset is loaded)
   checks the **taxonomy catalog** to see whether the query mentions a known
   domain/room/topic — if so it adds a filter to narrow the pool.
3. Mem0 runs the vector search against Qdrant and returns scored hits.
4. The app shapes the result for the endpoint: rich (Claude) or lean snippets
   with `id`/`title`/`url` (ChatGPT). `fetch(id)` returns the full document.

**Explicit filters:** pass `domain`/`hall`/`room`/`topic` to `reliquary_search` to
*hard-restrict* results to that taxonomy slice — this overrides the query-text
routing in step 2, giving predictable retrieval when you know where to look. The
response echoes the applied `filters`. A filter value matches the slug form that
writes and imports store (`domain="Work Notes"` finds `work-notes`) and also its
spelling as given, so records and pages stored by older versions under
`Work Notes` are still found; `reliquary_list_pages` filters `domain` the same way.

### Endpoints

| Path | Method | Auth | Purpose |
|------|--------|------|---------|
| `/claude/mcp` | POST | Bearer or OAuth | Full MCP: `reliquary_status`, `reliquary_search`, `reliquary_fetch`, `reliquary_add_memory`, `reliquary_delete`, image/blob tools |
| `/openai/mcp` | POST | Bearer or OAuth | Lean MCP: `search`, `fetch`, + write/image tools — same write capability as Claude, gated by token scope |
| `/gemini/mcp` | POST | OAuth or Bearer | The same lean MCP for Gemini; results also carry their data as JSON text, plus server `instructions` (see the README's "Connecting Gemini") |
| `/uploads/{upload_id}` | POST | Same MCP bearer (write) | Raw binary upload endpoint returned by `reliquary_create_image_upload`; finalize with `reliquary_commit_image_upload` |
| `/healthz` | GET | none | Liveness check |
| `/status` | GET | Claude bearer | Config + taxonomy introspection |
| `/reliquary/search?q=` | GET | Claude bearer | Raw debug search (returns memories directly) |
| `/.well-known/oauth-*`, `/oauth/*` | — | — | OAuth 2.1 discovery / authorize / token / revoke |
| `/favicon.ico`, `/icon[-<size>].png` | GET | none | Brand assets (also embedded in MCP `serverInfo`) |

> `delete`/`reliquary_delete` (write-gated, same as `add_memory`) removes a memory by
> id. It only deletes memories **written through this server** — imported corpus
> records are protected, so an agent can't erase your curated corpus. `add_memory`
> returns the new id so a write can be undone without a search.
>
> Write tools drop server-managed keys from caller `metadata` (`blob_ref`,
> `blob_mime`, `blob_size`, `import_record_id`, `import_content_hash`,
> `source_group`, `upload_id`) and the reserved kinds `image`, `synthesis`,
> `correction` and `live_chat_turn`. `domain`/`hall`/`room`/`topic` are stored in
> the catalog's slug form (`"Dev Tools"` → `dev-tools`), so the advertised filter
> values reach them.

### Binary image uploads

`reliquary_add_image` remains the simplest MCP-only path: send `image_base64`, or provide a
public `source_url` that Reliquary can fetch server-side. For clients that can
make ordinary HTTP requests but should not push large base64 strings through MCP,
use the discoverable upload flow:

1. Call `reliquary_create_image_upload` with optional `mimetype`, `size`, and `filename`.
2. `POST` the raw bytes to the returned `upload_url` using the `method` and
   `headers` from the `reliquary_create_image_upload` response — these include the
   `Content-Type` and the same `Authorization: Bearer` token you use for this MCP
   endpoint. Anonymous uploads are rejected with `401` before any bytes are read.
3. Call `reliquary_commit_image_upload` with the `upload_id` and `caption`.

Upload slots are short-lived and one-time use, and are bound to the endpoint that
minted them (a slot created on `/claude/mcp` can only be uploaded/finalized with
the Claude bearer). Finalizing also goes through the MCP write tool, and the
result shape matches `reliquary_add_image`: `blob_id`, `memory_id`, signed `url`,
`mimetype`, `size`, and `user_id`.

---

## What you need

**Minimum (Docker path — recommended):**

- A Linux/macOS host with **Docker** + the Compose plugin. A small CPU box is
  fine; ~2 GB RAM free is comfortable for the embedder + Qdrant.
- ~1–2 GB disk for the embedding model + your vectors.
- No GPU, no OpenAI key, no chat LLM for retrieval-only use.

**For external access (so Claude.ai / ChatGPT can reach it):**

- A way to expose the port over **public HTTPS** — a Cloudflare Tunnel, Caddy,
  Traefik, or ngrok. (See [External access](#external-access). Note: a private
  Tailscale address is **not** reachable by ChatGPT's servers.)

**For a manual (non-Docker) install:**

- Python 3.12+, a running Qdrant, and an embedding backend (Ollama, LM Studio,
  or an external embeddings API).

---

## Setup

### Docker (recommended)

```bash
git clone https://github.com/c0ze/reliquary.git
cd reliquary

cp .env.example .env                 # set RELIQUARY_CLAUDE_MCP_TOKEN etc.
cp config.example.yaml config.yaml   # points at the qdrant + embedder services

# The app runs as uid 100 / gid 101. Docker creates missing bind-mount
# directories as root, which the app cannot write, so create them first:
mkdir -p data/blobs data/compiled data/state corpus
sudo chown -R 100:101 data

docker compose up -d                 # qdrant + embedder (+ model pull) + app
curl -s http://127.0.0.1:8787/healthz
```

Three services come up: **qdrant**, **embedder** (Ollama; a one-shot
`embedder-pull` fetches `nomic-embed-text` on first boot and skips the pull
once the model is present), and **app** on `127.0.0.1:8787`. The port is bound
to loopback on purpose — put a TLS terminator in front of it (see
[External access](#external-access)). `docker compose ps` shows the app and
Qdrant health (the app probes `/healthz`, Qdrant `/readyz`).

If you would rather not manage host ownership, replace the three `./data/...`
bind mounts in `docker-compose.yml` with named volumes: the image creates
`/data/blobs`, `/data/compiled` and `/data/state` owned by the app user, and
Docker copies that ownership into a new named volume.

Generate strong tokens:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

### Manual (no Docker)

```bash
pip install -r requirements.lock          # the exact set the image ships
# Run Qdrant somewhere (docker run -p 6333:6333 qdrant/qdrant), and an embedder.
python app/server.py --config config.yaml --host 127.0.0.1 --port 8787 --no-chat-upstream
```

`--no-chat-upstream` runs MCP-only (no OpenAI chat-completion passthrough), which
is what you want for a pure memory server. Install from `requirements.lock`,
not `requirements.txt`: the latter pins only the direct dependencies and lets
some 30 transitive packages float to whatever is newest.

---

## Configuration reference

Behaviour is driven by **environment variables** (`.env`) and a **Mem0 config
file** (`config.yaml`). Run `python app/server.py --help` for every flag.

### Environment variables

| Variable | Default | Purpose |
|----------|---------|---------|
| `RELIQUARY_CLAUDE_MCP_TOKEN` | — | Bearer for `/claude/mcp` (required for write + OAuth) |
| `RELIQUARY_OPENAI_MCP_TOKEN` | — | Bearer for `/openai/mcp` (OAuth also works; required for any access, write-capable by scope) |
| `RELIQUARY_GEMINI_MCP_TOKEN` | — | Optional bearer for `/gemini/mcp` (Gemini connects with OAuth) |
| `RELIQUARY_OAUTH_CLIENT_ID` | — | Pin the OAuth client id; only this id is accepted |
| `RELIQUARY_OAUTH_ALLOW_REGISTRATION` | `true` | Allow `POST /oauth/register` (DCR). Disable after the connector registers once |
| `RELIQUARY_OAUTH_VERBATIM_TOKEN` | `false` | Return the master bearer verbatim instead of a derived, revocable token. A read-only grant (`scope=read`) still gets a derived read token, since the master bearer always grants write |
| `RELIQUARY_DATASET_PATH` | — | Curated JSONL (or dir) enabling taxonomy routing + `fetch` bootstrap docs |
| `RELIQUARY_EMBEDDER_PROVIDER` / `_MODEL` / `_BASE_URL` / `_API_KEY` / `_DIMS` | — | Synthesize an embedder block without editing `config.yaml` |
| `RELIQUARY_NATIVE_HYBRID` | `auto` | `auto`/`on`/`off` — detect/assume/disable mem0's server-side BM25 hybrid; see [Native hybrid search](#native-hybrid-search) |
| `RELIQUARY_CLAUDE_MCP_PATH` / `RELIQUARY_OPENAI_MCP_PATH` / `RELIQUARY_GEMINI_MCP_PATH` | `/claude/mcp` / `/openai/mcp` / `/gemini/mcp` | Override endpoint paths |
| `RELIQUARY_USER_ID` | `default` | Mem0 user_id for retrieval and writes; `app/ingest.py` reads it too, so imports land where the server looks |
| `RELIQUARY_STATIC_TOKENS` | — | Extra named bearers with their own scope: `label:scope:token` entries separated by `;`, scope `read` or `write` (only `write`, the legacy `mcp` or an empty scope grants write; an unrecognised scope such as `rw` is read-only) |
| `RELIQUARY_IMAGE_URL_INGEST` | `true` | Let `add_image` fetch a `source_url` server-side (public addresses only). Set `false` for no outbound requests on a caller's behalf; a blank value also means false |
| `RELIQUARY_MEMORY_CONCURRENT_READS` | auto | `true`/`false` forces concurrent or serialized memory reads; unset = concurrent only for a Qdrant server (a blank value means false) |
| `RELIQUARY_AUDIT_LOG` | — | Append a JSONL line per write (add/update/delete) to this path |
| `RELIQUARY_RATE_LIMIT_WRITES` / `RELIQUARY_RATE_LIMIT_SEARCHES` | `0` | Per-token calls per minute for write / search+fetch tools (`0` = unlimited) |
| `RELIQUARY_METRICS_PUBLIC` | `false` | Serve `GET /metrics` without auth |
| `RELIQUARY_WRITEBACK_PATH` | — | With `--writeback` (chat proxy only): also append turns to this Markdown file |
| `MEM0_TELEMETRY` | `false` | Mem0's own usage telemetry to PostHog. Reliquary defaults it off (image, compose and both CLIs); `true` opts in |

Integer variables treat a blank value as the default and stop with the
variable's name on anything else. Keep comments on their own lines in env
files: `docker run --env-file` and systemd read `432000  # 5 days` as the value.

### Key CLI flags

| Flag | Default | Purpose |
|------|---------|---------|
| `--config` | `~/.mem0/config.yaml` | Mem0 config path |
| `--host` / `--port` | `127.0.0.1` / `8787` | Listen address |
| `--user-id` | `default` (`RELIQUARY_USER_ID`) | Default Mem0 user_id for retrieval |
| `--memory-limit` | `5` | Max memories returned |
| `--memory-threshold` | none | Optional minimum similarity score |
| `--no-chat-upstream` | off | MCP-only (disable chat-completion passthrough) |
| `--memory-concurrent-reads` | auto | Force concurrent reads (auto: concurrent only for server-backed Qdrant) |
| `--mcp-allowed-origin` | localhost origins | Allowed `Origin` for MCP endpoints (repeatable; adds to the loopback defaults) |

### `config.yaml` (Mem0)

```yaml
vector_store:
  provider: qdrant
  config:
    host: qdrant            # compose service name
    port: 6333
    embedding_model_dims: 768   # MUST match the embedder's output

embedder:
  # Ollama exposes an OpenAI-compatible /v1/embeddings, so mem0's "openai"
  # provider can point straight at it (no extra Python dependency).
  provider: openai
  config:
    model: nomic-embed-text
    openai_base_url: http://embedder:11434/v1
    api_key: ollama         # unused by Ollama, but the client requires a value
    embedding_dims: 768

llm:
  # mem0 instantiates an LLM client at startup even in MCP-only mode, so it
  # needs *a* valid llm section. It's never called for search/fetch/add, so a
  # dummy pointing at the embedder endpoint is enough.
  provider: openai
  config:
    model: nomic-embed-text
    openai_base_url: http://embedder:11434/v1
    api_key: ollama
```

---

## Importing & ingesting data

Reliquary ingests **JSONL** — one record per line:

```json
{"id": "stable-unique-id", "text": "the full text to embed and return", "metadata": {"title": "...", "domain": "infra", "room": "nas", "source_ref": "/path/or/url"}}
```

| Field | Required | Notes |
|-------|----------|-------|
| `id` | ✅ (string) | Stable, unique. Re-ingesting the same id **updates** it (or skips it when unchanged) |
| `text` | ✅ (non-empty string) | What gets embedded *and* returned. Include a small provenance header if useful |
| `metadata` | ✅ (object) | `title` → result title; an `http(s)://` `source_url`/`source_ref` → document URL (other values stay provenance only); `domain`/`hall`/`room`/`topic` → routing |

The importer checks every line before it writes anything and stops with the
file and line number on a bad record. It stores `domain`/`hall`/`room`/`topic`
as slugs (`Work Notes` → `work-notes`, `Günlük` → `günlük`: case-folded,
letters and digits of any script, other runs become `-`), the same form the
routing advertises. Mem0 sets every memory's own `created_at`/`updated_at` to
the import time, so dates in your metadata (`updated_at`, `created_at`,
`timestamp`, `date`) are also kept as `source_updated_at`/`source_created_at`
and the search recency tiebreaker uses those.

### Ingest CLI

```bash
python app/ingest.py corpus.jsonl --config config.yaml

# multiple files / a directory of *.jsonl:
python app/ingest.py exports/ notes.jsonl --config config.yaml

# preview without writing:
python app/ingest.py corpus.jsonl --config config.yaml --dry-run

# only first N records:
python app/ingest.py corpus.jsonl --config config.yaml --limit 100
```

| Flag | Purpose |
|------|---------|
| `dataset` (positional) | One or more JSONL files or directories of `*.jsonl` |
| `--user-id` | user_id attached to every record; default `RELIQUARY_USER_ID` or `default`. It must match the server's `--user-id`, or the records are invisible |
| `--incremental` / `--no-incremental` | **On by default:** match records to earlier imports by `id`, update the changed ones and skip the unchanged ones, so re-running never duplicates. `--no-incremental` adds every record blindly — only for an empty collection |
| `--limit N` | Ingest only the first N unique records |
| `--dry-run` | Show what would be imported, call nothing |
| `--infer` / `--no-infer` | Let Mem0 extract atomic facts with the LLM before writing (default **off**, so raw records are stored verbatim) |

**Run ingest with the same config and embedder as the server**, so the vectors
land in the same space. With the Docker stack, put the JSONL in `./corpus` (or
point `CORPUS_HOST_DIR` elsewhere); compose mounts it read-only at `/corpus`:

```bash
docker compose run --rm app python app/ingest.py /corpus/corpus.jsonl \
  --config /config/config.yaml
```

Leave `--user-id` off so it uses the same `RELIQUARY_USER_ID` (default
`default`) as the server. Set `RELIQUARY_DATASET_PATH=/corpus/corpus.jsonl` in
`.env` to enable taxonomy routing from the same file.

Records imported by an earlier version get their slugged taxonomy and source
dates on the next incremental run: those whose metadata carries a date, or a
taxonomy value that was not already a slug, are rewritten (and re-embedded)
once; the rest are skipped. Their content hash is unchanged, so compiled pages
are not marked stale by it.

Earlier versions added every record on every run unless `--incremental` was
given, so a collection can hold several copies of one record. An incremental
run brings every copy to the record's current text and metadata (it deletes
none) and treats a record as unchanged only when all its copies are, so an old
copy cannot surface an outdated snippet; the summary line counts the duplicate
copies it found. To get rid of them, re-import into an empty collection.

> ⚠️ **The embedder defines the vector space.** If you change the embedding model
> (or its dimensions), existing vectors become incomparable — **re-ingest** the
> whole corpus afterwards.

---

## Example: ingesting an Obsidian vault

[`examples/obsidian_to_jsonl.py`](https://github.com/c0ze/reliquary/blob/main/examples/obsidian_to_jsonl.py)
walks a vault, reads each note's frontmatter + body, and emits the JSONL format
above. It derives the taxonomy from your folder layout:
`<domain>/<hall>/…/<note>.md`.

```bash
# 1) Convert your vault to JSONL (skip private folders):
python examples/obsidian_to_jsonl.py ~/Documents/obsidian/myvault \
    -o corpus.jsonl \
    --exclude diary/private --exclude .trash

# 2) Ingest it (re-run both steps after editing notes; unchanged notes are skipped):
python app/ingest.py corpus.jsonl --config config.yaml
```

The app loads the catalog once at startup, so restart it after an ingest
(`docker compose restart app`) for `fetch` and routing to see the new corpus.

What it produces per note:

- **`id`** — `sha1(relative_path)[:16]`, stable across runs, so the
  (incremental) importer updates an edited note instead of adding it again.
  Moving or renaming a note changes its id; the old record stays until you
  delete it.
- **`text`** — a small header (`Vault`, `Path`, `Title`, frontmatter) followed by
  the note body, so the model sees provenance.
- **`metadata`** — `title` (frontmatter or filename), `source_ref` (path, kept
  as provenance; only `http(s)` values become document URLs), `tags`, and
  `domain`/`hall`/`room`/`topic` from the folder hierarchy.

The converter writes to a temporary file and renames it into place, so a
failure part-way leaves the previous `corpus.jsonl` intact.

The folder→taxonomy mapping in `taxonomy_for()` is deliberately simple — **edit
it to match your vault.** For example, if your vault is organised as
`Projects/<project>/<note>.md` you might map the project name to `domain` and the
note to `topic`. The richer and more consistent your taxonomy, the better the
routing.

The same pattern works for any source (Gemini/ChatGPT exports, a blog, Joplin) —
write a small converter that emits `{"id","text","metadata"}` and ingest it.

---

## Authentication

There are **two** auth surfaces, one per connector.

### ChatGPT — API key (Bearer)

ChatGPT connectors use a static API key. Add an MCP server at
`https://your-host/openai/mcp` with **API key / Bearer** auth, using
`RELIQUARY_OPENAI_MCP_TOKEN`. A valid token is always required — there is no
anonymous access.

The OpenAI endpoint is symmetric with Claude: a write-scoped token (the master
bearer, a `write` static token, or a write-scoped OAuth grant) gets the full
write tool set (`add_memory`, `update`, `delete`, image tools); a read-scoped
token is read-only. Scopes are space-separated word sets. An OAuth grant is
read-only when its scope holds a read word (`read`, `readonly`, `read_only`,
`search`) and no `write` (`read offline_access`, `openid read`, `mcp read`);
anything else, including no scope, `mcp` and unrecognised-only scopes such as
`openid`, keeps write. Static tokens fail closed: only `write` (or the legacy
`mcp` or an empty scope) grants write, and an unrecognised scope (`ro`, `rw`,
`reader`, ...) is read-only with a warning in the log.

### Claude.ai — OAuth 2.1 (with a built-in shim)

Claude.ai Custom Connectors speak OAuth. Reliquary ships a small OAuth 2.1 shim:

- **PKCE** (S256), **public client** (`token_endpoint_auth_methods_supported:
  ["none"]` — there is **no client secret**).
- **Dynamic Client Registration** — Claude self-registers at `/oauth/register`.
- The discovery chain: an unauthenticated call to `/claude/mcp` returns
  `401` + `WWW-Authenticate` pointing at `/.well-known/oauth-protected-resource`,
  which lists the authorization server, whose metadata lives at
  `/.well-known/oauth-authorization-server`.

**Adding the connector:**

1. In Claude.ai → Settings → Connectors → Add custom connector, set the URL to
   `https://your-host/claude/mcp`. **Leave OAuth Client ID and Secret blank** —
   Claude registers itself via DCR.
2. Claude opens a browser authorize page (`/oauth/authorize`). **Paste your
   `RELIQUARY_CLAUDE_MCP_TOKEN`** there and authorize. The connector receives a
   **derived, revocable** token (not the master; with
   `RELIQUARY_OAUTH_VERBATIM_TOKEN=true` a write grant receives the master
   bearer itself, but a read-only grant still gets a derived read token).
   The page shows the redirect
   host, the client_id, the raw scope and the access it will get (read-only or
   read and write); redirect URIs with userinfo (`user@host`), backslashes or
   control characters are refused.
3. Once it works, pin the client and lock down registration:
   ```bash
   RELIQUARY_OAUTH_CLIENT_ID=<the client_id Claude registered>
   RELIQUARY_OAUTH_ALLOW_REGISTRATION=false
   ```

> If a field *forces* a value, the pinned `RELIQUARY_OAUTH_CLIENT_ID` works as the
> Client ID and any string works as the Secret (it's a public client; the secret
> isn't validated). The real credential is the token you paste on the authorize
> page.

OAuth tokens are derived, resource-scoped, short-lived access tokens (default
**5 days**, `RELIQUARY_OAUTH_ACCESS_TOKEN_TTL=432000`) paired with a **rotating,
revocable refresh token** (non-expiring by default, with reuse detection), so the
connector renews silently instead of re-authorizing. The Docker Compose stack
persists tokens across restarts by default (host dir `./data/state`, override
with `STATE_HOST_DIR`); running outside Docker, **set `RELIQUARY_STATE_DIR`**
yourself — without it, every restart (e.g. a deploy) signs the connector out.
Revoke via `/oauth/revoke`: revoking a refresh token drops the whole rotation
family; revoking an access token removes just that token.

---

## Embeddings & the tokenizer

The **embedder** turns text into vectors; Qdrant stores and searches them. Two
rules tie the pieces together:

1. **Dimensions must match.** The embedder's output dimensionality must equal
   Qdrant's `embedding_model_dims`. The default model, `nomic-embed-text`, is
   **768-dim**, so the config uses `768` in both `embedder.config.embedding_dims`
   and `vector_store.config.embedding_model_dims`. Mismatch → ingest/search
   errors or garbage results.
2. **The model defines the space.** Query and stored vectors must come from the
   **same** model. Changing the embedder means re-ingesting (see above).

**Why `nomic-embed-text`?** It's small, CPU-friendly, **multilingual**, and
768-dim — a good default if your notes mix languages. mem0 talks to it through
Ollama's **OpenAI-compatible `/v1/embeddings`** endpoint, so you use mem0's
`openai` embedder provider with no extra Python dependency.

> **Heads-up on TEI:** HuggingFace's Text-Embeddings-Inference server **fails to
> load** `nomic-embed-text-v1.5` (a duplicate `max_position_embeddings` field in
> its `config.json`). That's why the default stack uses Ollama, not TEI. If you
> want TEI, pick a model it can parse and update the dims.

There is no separate "tokenizer" to configure — tokenization is internal to
whichever embedding model you choose. You only ever set the **model** and its
**dimensions**.

---

## Embedder alternatives

mem0 supports several embedder providers. Reliquary's `ingest.py` can also
synthesize a provider from `RELIQUARY_EMBEDDER_*` env vars. Common choices:

| Option | Provider in config | Pros | Cons / notes |
|--------|--------------------|------|--------------|
| **Ollama** (default) | `openai` → `http://host:11434/v1` | Zero extra deps, multilingual `nomic-embed-text`, CPU-fine, easy model pulls | Slightly slower than a tuned server |
| **LM Studio** | `lmstudio` (auto-detected on `:1234`/`api_key: lm-studio`) | Nice GUI, GGUF models, runs `nomic-embed-text-v1.5` | Desktop-oriented; you manage the server |
| **External API (OpenAI, etc.)** | `openai` with a real key | Fast, no local compute, high quality (`text-embedding-3-*`) | Sends your text to a third party; costs money; remember its dims (1536/3072) |
| **TEI (HF)** | `huggingface` / OpenAI-compat | Very fast on GPU | Can't parse some configs (see nomic note); GPU-oriented |

**Recommendation:** start with the **Ollama default**. Move to an external API
only if you want maximum quality and don't mind sending text out; move to LM
Studio if you already run it. Whatever you pick, **keep `embedding_model_dims` in
sync** and re-ingest after a change.

Swap models in the Docker stack by editing the `embedder` image/model in
`docker-compose.yml` **and** the model + dims in `config.yaml` together.

---

## Native hybrid search

By default, retrieval is pure dense (cosine) similarity over Qdrant, plus
reliquary's own `get_all` lexical fallback scan for queries that look like an
exact identifier (the recall case from #28 — a low-similarity but exact token
match in a user-write). mem0 2.0.20 can also do **server-side BM25 hybrid**:
Qdrant scores a sparse BM25 vector alongside the dense one and mem0 uses it to
re-rank the dense candidate pool.

**Important — this is dense-anchored, not independent.** The BM25 score only
re-ranks whatever the dense search already retrieved; it is not a full
keyword index laid over the whole corpus. A keyword-only match that falls
outside the dense top-N is not injected into the results. That's why
reliquary keeps its exact-identifier `get_all` fallback even with hybrid
active — hybrid improves ordinary (natural-language) retrieval quality and
removes the need for the broad lexical scan on those queries, but it isn't a
substitute for the fallback on exact-identifier lookups.

**Enable it (opt-in, three steps):**

1. **Install `fastembed`** — not part of the default image, to keep it lean:
   ```bash
   pip install -r requirements-hybrid.txt
   ```
   (Or bake it into a derived image, or `pip install fastembed` inside the
   running container.) mem0 loads it via
   `SparseTextEmbedding(model_name="Qdrant/bm25")` once it's importable.
2. **Point `config.yaml` at a fresh collection.** mem0 only provisions the
   Qdrant `bm25` sparse-vector slot when it **creates** a collection.
   Existing collections predate the slot and stay dense-only forever — set a
   new `vector_store.config.collection_name`, or drop/recreate the old one.
3. **Reindex your corpus** into the new collection:
   ```bash
   python app/ingest.py corpus.jsonl --config config.yaml --user-id default
   ```

Control detection with `RELIQUARY_NATIVE_HYBRID` (also `--native-hybrid`):

| Value | Behavior |
|-------|----------|
| `auto` (default) | Detects a `bm25` sparse slot on the live collection **and** that `fastembed` is importable; if both hold, treats hybrid as active |
| `on` | Assumes hybrid is active without probing — use once you're certain the collection + dependency are in place |
| `off` | Always runs the `get_all` lexical fallback for every query, as if hybrid weren't available |

In `auto` mode reliquary probes mem0's BM25 encoder at startup, so first boot
may briefly load (and on first ever use, download) the `Qdrant/bm25` model; if
the encoder can't load, reliquary fails safe to dense + the exact-id lexical
fallback (and `/status` reports `dense+lexical-fallback`).

**Verify it's live:** `GET /status` (or the `reliquary_status` MCP tool)
reports `"search_mode": "hybrid"` when native hybrid is detected/assumed
active, or `"search_mode": "dense+lexical-fallback"` otherwise.

```bash
curl -s -H "Authorization: Bearer $RELIQUARY_CLAUDE_MCP_TOKEN" \
  http://127.0.0.1:8787/status | grep search_mode
```

Either way, the exact-identifier `get_all` fallback is retained — only the
broad scan for ordinary queries is skipped once hybrid is confirmed active.

---

## External access

The app binds to `127.0.0.1:8787` by design. To let Claude.ai / ChatGPT reach
it, put a **public HTTPS** terminator in front. Options, roughly best-first for
this use case:

### Cloudflare Tunnel (recommended)

A persistent outbound tunnel — no open inbound ports, free, stable hostname,
TLS handled by Cloudflare.

```bash
cloudflared tunnel login
cloudflared tunnel create reliquary
# route a hostname to the local app:
cloudflared tunnel route dns reliquary mem0.example.com
# config.yml: ingress → service: http://127.0.0.1:8787
cloudflared tunnel run reliquary
```

Then point both connectors at `https://mem0.example.com/claude/mcp` and
`…/openai/mcp`. Narrow the tunnel to the needed paths if you like
(`/claude/*`, `/openai/*`, `/gemini/*`, `/uploads/*`, `/oauth/*`, `/.well-known/*`,
`/healthz`; add `/blobs/*` for signed image links, see [INGRESS.md](INGRESS.md)).

### Caddy / Traefik (own domain + server)

If you already run a reverse proxy with a public IP, terminate TLS there and
`proxy_pass` to `127.0.0.1:8787`. Caddy gets you automatic Let's Encrypt in two
lines:

```caddyfile
mem0.example.com {
    reverse_proxy 127.0.0.1:8787
}
```

### ngrok (quick / temporary)

```bash
ngrok http 8787
```

Great for testing; the free tier gives an ephemeral hostname that changes each
run (you'll re-add the connector). Fine to validate the flow, not ideal as a
permanent endpoint.

### Tailscale — works for Claude, **not** for ChatGPT

Tailscale (or Tailscale Funnel) is excellent for **private** access from your own
devices and the Claude desktop/mobile apps on your tailnet. But a plain tailnet
address (`100.x` / `*.ts.net` MagicDNS) is **CGNAT and not publicly routable**,
so **ChatGPT's servers cannot reach it** — that's a classic cause of a `424
Failed Dependency` in the ChatGPT connector. Use **Tailscale Funnel** (which does
expose a public `*.ts.net` HTTPS URL) or a Cloudflare Tunnel for ChatGPT.

| Method | Public to ChatGPT? | Stable host? | Inbound ports? | Best for |
|--------|--------------------|--------------|----------------|----------|
| Cloudflare Tunnel | ✅ | ✅ | none | Permanent, both connectors |
| Caddy/Traefik | ✅ | ✅ | 443 | You own a server + domain |
| ngrok | ✅ | ✗ (free) | none | Quick tests |
| Tailscale (tailnet) | ❌ | ✅ | none | Private/Claude-only |
| Tailscale Funnel | ✅ | ✅ | none | Public via tailnet |

---

## Compilation layer

Reliquary maintains two Qdrant collections: the raw corpus (all ingested memories)
and a **compiled synthesis layer** that stores versioned, human-readable synthesis
pages sitting above the raw records.

The compiled layer is **on by default** and is kept in its own collection
(`reliquary_compiled`). Each synthesis page has a stable slug, a blob-backed body
(markdown + YAML frontmatter), and a full revision history. The page registry lives
on disk at `/data/compiled` (bind-mounted via `COMPILED_HOST_DIR` in Compose).

To **disable** the compiled layer — for lightweight or read-only deployments — set
`RELIQUARY_COMPILED_COLLECTION` to an empty string in your `.env`. When the collection
name is empty the compiled layer is fully inactive — a complete query-time no-op:
no reads, no writes, no second collection required.

```env
# disable compiled layer
RELIQUARY_COMPILED_COLLECTION=
```

Key environment variables:

| Variable | Default | Purpose |
|---|---|---|
| `RELIQUARY_COMPILED_COLLECTION` | `reliquary_compiled` | Qdrant collection name. Empty = disabled. |
| `COMPILED_HOST_DIR` | `./data/compiled` | Compose only: host path bind-mounted to `/data/compiled`. |
| `RELIQUARY_COMPILED_DIR` | `/data/compiled` | Container path for the page registry + vault export. |
| `RELIQUARY_SCHEMA_PATH` | *(built-in)* | Path to an editable memory constitution file. |
| `RELIQUARY_LINT_COVERAGE_MIN` | `8` | Raw record threshold before lint flags a gap. |
| `RELIQUARY_RETRIEVAL_STATS_PATH` | *unset* | Path to an append-only JSONL retrieval-event log. Opt-in, best-effort — a write failure never breaks a request. |
| `RELIQUARY_LINT_COLD_MIN_EVENTS` | `200` | Minimum total retrieval events before lint proposes never-retrieved records for archive. |

**Retrieval usage stats.** When `RELIQUARY_RETRIEVAL_STATS_PATH` is set, the
server appends an event to that JSONL log for each search hit and fetch. Nothing
reads it live — `python app/lint.py` aggregates it offline (`--stats-path`, or the
env var) into two additional proposal categories, alongside the existing ones.
The log rotates at 16 MiB, keeping one previous file (`<path>.1`), so it stays
bounded and older events age out of the counts:

- **`cold_records`** — imported records that have not been retrieved within the
  retained log; candidates to archive. Suppressed until the log has
  at least `RELIQUARY_LINT_COLD_MIN_EVENTS` (default `200`, `--cold-min-events`)
  total events, so a freshly-enabled or sparse log doesn't flag live corpus.
- **`hot_topics`** — domain/topic pairs with `>= --hot-topic-min` retrievals
  (default: `--coverage-min`) and no current synthesis page; candidates to
  compile with `reliquary_compile_page`.

Both are proposals only, surfaced the same way as everything else lint reports
(and via the `reliquary://needs-review` MCP resource) — nothing is auto-applied.

Lint also reports two integrity categories, with or without stats:

- **`unindexed_pages`** — current pages with no vector-index record, so search
  never returns them, and pages whose index entry a failed compile could not
  confirm matches the restored revision (`index_confirmed: false` in the
  `index_failed` result); re-file them with `reliquary_compile_page`. Also listed
  under `unindexed` in `reliquary://needs-review`.
- **`orphan_blobs`** — blobs with no owning memory, no page revision and no
  pending upload slot (an abandoned upload, a crash mid-write). Pass
  `--state-dir` (or set `RELIQUARY_STATE_DIR`) so lint can see the server's
  pending upload slots; without it, in-flight uploads are listed too.

Expired upload slots are reaped by a background pass that startup, memory
writes, new upload slots and expired upload POSTs or commits start; no request
waits for it, and shutdown cancels it (a lookup still blocked in the memory
backend after a short grace period is left running and applies nothing; its
slots are settled after the next start). Slot creation, the upload POST and
each commit attempt first persist the slot table; if that write fails they
change nothing and answer `state_write_failed` (HTTP 503 for the POST), so
retry once storage recovers. Uploaded bytes are only released or
handed to a caption when their owner is certain; otherwise they are kept (lint
reports the leak). A slot whose commit never started is released at expiry. A
slot whose commit was attempted is first checked for a caption carrying its
`upload_id` under every user an attempt recorded (a commit can stop after
writing the caption): the bytes go to that caption, or are released if there is
none. While the memory backend cannot be read, the slot is kept in
`pending_uploads.json` and retried at most once a minute, so lint does not
report its blob as an orphan. A commit retry runs the same check first.
Deleting a caption whose upload slot is still pending retires that slot and its
bytes with it (or answers `upload_in_progress` while a commit or the settling
pass holds the slot). Slots left by a build without upload markers are
forgotten at startup without touching their bytes: commit answers
`unknown_upload` and the client uploads again.

---

## Project context & governance

Reliquary stays a generic, domain-neutral memory tool by default. A coding agent
can *opt into* light project-awareness — soft, never enforced.

**Supplying context.** Pass a `context` object in a search call, or set headers:

```json
{ "query": "...", "context": { "client": "codex", "git_root": "/home/user/projects/reliquary", "repo": "c0ze/reliquary" } }
```

| Header | Purpose |
|---|---|
| `X-Reliquary-Repo` | `owner/name`; biases toward that repo's memory |
| `X-Reliquary-Git-Root` | absolute repo path (basename used when no `repo`) |
| `X-Reliquary-Cwd` | working directory (informational only) |
| `X-Reliquary-Client` | informational client id |

Args take precedence over headers. With no repo/git-root signal, behavior is
identical to a non-repo session. `cwd`/`git_root` are opaque strings — Reliquary
never reads the filesystem at those paths.

**What context does.** Search applies a soft score bonus so this repo's memory
(records with `room=<repo-slug>`) leads, with dev-domain memory a weaker second.
Nothing is filtered out.

**Orientation.** `reliquary_capabilities` (`capabilities` on the lean endpoint) returns a
concise summary — what Reliquary is, the tools, read/write + protection rules,
taxonomy, and whether project context is active. Call it first.

**Corrections.** Imported corpus records are read-only. To fix one without mutating
it, `reliquary_propose_update` files a linked user record (`kind=correction`, `status=proposed`,
`target_id`); the original stays immutable. Search shows a correction beside its
original (the duplicate filter never merges them), and lean `search` results mark it
with `kind`, `status` and `target_id`. Protected-record and scope errors return
a `suggested_action` telling the agent what to do next.

**Backend outages.** When Qdrant or the embedder does not answer, search, fetch,
update, delete and propose_update return an error with code `backend_unavailable`
rather than an empty result or "not found", and `/status` and `reliquary_status`
report `"status": "degraded"`. Unexpected tool errors return only an `error_id`;
the details are in the server log under that id.

**Provenance.** The `reliquary://sources` resource reports where memories came from,
grouped by source and import vs. user-write, with private/public status.

---

## Operations

```bash
# Status / logs
docker compose ps
docker compose logs -f app
curl -s http://127.0.0.1:8787/healthz

# Authed status (config + taxonomy); "status" is "degraded" when the memory
# backend does not answer the count probe
curl -s -H "Authorization: Bearer $RELIQUARY_CLAUDE_MCP_TOKEN" http://127.0.0.1:8787/status

# Memory count (point count in Qdrant)
#   shown as approx_memory_count in /status and the reliquary_status tool

# Upgrade the app (the example compose builds it from this checkout)
git pull && docker compose build app && docker compose up -d app
# (if you run a published image instead of `build: .`:
#  docker compose pull app && docker compose up -d app)

# Back up your vectors (named volume)
docker run --rm -v reliquary_qdrant_storage:/data -v "$PWD":/backup alpine \
    tar czf /backup/qdrant-backup.tgz -C /data .
```

- **Reads & concurrency:** an embedded on-disk Qdrant is **not** read-thread-safe,
  so reads are serialized; a Qdrant **server** allows concurrent reads (the app
  auto-detects and logs which). The Docker stack uses a server, so reads run
  concurrently.
- **Pinned deps:** the image installs from `requirements.lock`, so the runtime
  can't drift. Bump deliberately, regenerate the lock with the command in
  `requirements.txt` (it pins `--python-platform` so the lock is resolved for
  the Linux image even on a Mac), re-test.

---

## Troubleshooting

| Symptom | Cause | Fix |
|---------|-------|-----|
| **Search returns nothing, but ingest worked** | mem0 major-version API drift (2.0 moved the entity id into `filters={"user_id": …}` and renamed `limit`→`top_k`) | Use a build that targets your mem0 version; deps are pinned in `requirements.lock` to prevent this |
| **App restarts forever; logs say `RELIQUARY_STATE_DIR '/data/state' is not writable`** (or a blob/compiled dir `PermissionError`) | Docker created the bind-mounted `./data/...` directories as root; the app runs as uid 100 / gid 101 | `mkdir -p data/blobs data/compiled data/state && sudo chown -R 100:101 data`, then `docker compose up -d app` (or use named volumes) |
| **Ingest succeeded but search finds none of it** | The records were ingested under another `--user-id` than the server's (e.g. `me` vs `default`) | Re-run ingest without `--user-id` (or with the server's); set `RELIQUARY_USER_ID` once in `.env` to change both |
| **`RELIQUARY_… must be an integer, got '432000   # 5 days'`** | An inline comment in an env file read by `docker run --env-file` or systemd | Move the comment to its own line |
| **`PermissionError: '/nonexistent'` at startup** | Non-root container user had no writable `HOME`; mem0 writes `~/.mem0` | Fixed in the image (real `HOME`); if self-hosting, set `HOME` to a writable dir |
| **`OpenAIError: Missing credentials`** | mem0 instantiates an LLM client at init even MCP-only | Add the dummy `llm` section (see config) pointing at the embedder with any api_key |
| **TEI: `duplicate field max_position_embeddings`** | TEI can't parse `nomic-embed-text-v1.5`'s config | Use Ollama (default), or a TEI-parseable model |
| **ChatGPT 424 Failed Dependency** | Endpoint not publicly reachable (e.g. a tailnet `100.x` address) | Use a public HTTPS path (Cloudflare Tunnel / Tailscale Funnel) |
| **ChatGPT/Claude shows the connector but "no tools"** | Stale connector cache on the client; never ran `tools/list` | Refresh / remove + re-add the connector; reload the page |
| **Claude OAuth "stuck" after metadata fetch** | Cached auth flow on Claude's side | Reload the page / retry Connect; the server flow is stateless and re-runnable |
| **`GET /…/mcp → 405`** | Optional server-initiated SSE stream not offered | Harmless and spec-allowed; the client falls back to POST |

To watch a live connector handshake, tail the app logs and look for the
sequence: `/.well-known/*` → `/oauth/register` → `/oauth/authorize` →
`POST /claude/mcp 200`.

---

## Security notes

- **Default-closed.** Every endpoint requires a valid token; there is no
  anonymous access. Write vs read is decided by token scope, identically for the
  Claude, OpenAI and Gemini endpoints.
- **Use distinct tokens** for the Claude and OpenAI endpoints so one leak doesn't
  grant both.
- **Request size limits.** `/oauth/*` bodies are capped at 64 KiB; MCP, `/v1/*`
  and `/reliquary/search` bodies at the base64 size of `RELIQUARY_BLOB_MAX_BYTES`
  plus 1 MiB (about 41 MiB by default, enough for an inline image at the blob
  limit; no cap when the blob limit is `0`). Larger bodies, or a larger
  `Content-Length`, get `413`. `/uploads/*` keeps its own blob limit.
- **`/v1/*` passthrough** refuses paths containing `..` (also percent-encoded),
  `//` or `\` with `400`, and forwards only `Authorization`, `api-key`,
  `x-api-key`, `Content-Type`, `Accept`, `User-Agent`, `OpenAI-Organization`,
  `OpenAI-Project`, `OpenAI-Beta` and `X-Request-Id` upstream. The
  `x-reliquary-query` / `x-reliquary-user-id` response headers are
  percent-encoded UTF-8 when the text is not plain ASCII.
- **OAuth tokens are derived & revocable.** A short-lived, resource-scoped access
  token (default 5 days) pairs with a **rotating refresh token** (non-expiring by
  default, with reuse detection) so it renews silently. The Docker Compose stack
  persists tokens across restarts by default (see `STATE_HOST_DIR`); outside
  Docker, set `RELIQUARY_STATE_DIR` yourself — without it, a restart signs
  connectors out. Revoking a *refresh* token via `/oauth/revoke` drops the whole
  rotation family; revoking an access token removes just that token. The state
  files store SHA-256 hashes of the tokens, never the tokens; files written by
  older versions are converted on first load. The conversion is one-way: a
  version before 0.5.2 cannot use converted files (it rejects every client's
  token), so copy `oauth_tokens.json` and `oauth_refresh_tokens.json` aside
  before upgrading if you might roll back, and restore them with the old image.
- **MCP sessions are bounded per credential**: one credential holds at most 128
  of the 512 sessions, and a full table evicts the caller's own oldest
  session first. A session belongs to the credential and endpoint that
  initialised it: any other credential, or the other endpoint, gets `404`
  (unknown session) when it uses the id, and its `DELETE` leaves the session
  alone. Sessions saved by versions that did not record an owner are dropped
  at startup; their clients get `404` and initialise a new session, as after
  the idle timeout.
- **Publish only behind TLS**, and prefer narrowing your proxy to the
  `/claude/*`, `/openai/*`, `/gemini/*`, `/uploads/*`, `/oauth/*`, `/.well-known/*`, `/healthz`
  paths. (`/uploads/*` requires the same write bearer as the MCP endpoint that
  minted the slot.) Add `/blobs/*` if signed image links and search-view images
  should work outside your network (unsigned requests get `403`).
- **Don't commit secrets or your corpus.** `.env`, `.env.*` (except
  `.env.example`), `config.yaml`, `*.jsonl`, and `qdrant_storage/` are gitignored.
- **Mem0 telemetry is off.** Mem0 sends anonymous usage events to PostHog
  unless `MEM0_TELEMETRY` is false; the image, compose file and both CLIs
  default it to `false`. Set `MEM0_TELEMETRY=true` to opt in.
- **Server-side URL fetches.** `add_image` with a `source_url` makes the
  server fetch that URL (public addresses only, every DNS answer checked). Set
  `RELIQUARY_IMAGE_URL_INGEST=false` to turn it off.

---

## MCP transport notes

Reliquary implements MCP's current **Streamable HTTP** transport (single
endpoint, `POST`; `initialize` echoes the client's `protocolVersion` when it is
`2025-06-18`, `2025-03-26` or `2024-11-05`, and answers `2025-06-18` otherwise). A `POST` can return
JSON or an SSE (`text/event-stream`) body; the optional `GET`-as-SSE stream for
*server-initiated* messages is not offered (we return `405`, which the spec
permits).

The older two-endpoint **HTTP+SSE transport** (2024-11-05) is **deprecated** —
Streamable HTTP replaced it. SSE-the-format lives on *inside* Streamable HTTP, so
there's nothing to "migrate back" to. The brand icon is also advertised in the
MCP `serverInfo` (`title`, `websiteUrl`, and an embedded `icons` data-URI) so
connector UIs can display it.

---

*Built on [Mem0](https://github.com/mem0ai/mem0), [Qdrant](https://qdrant.tech),
and [Ollama](https://ollama.com). Licensed under MIT.*
