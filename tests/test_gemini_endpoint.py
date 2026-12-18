"""The Gemini endpoint (/gemini/mcp) and Google's non-rotating refresh tokens.

Each test names the Gemini (Connected Apps) fact it protects: Gemini does not
read structuredContent, negotiates MCP 2025-11-25, wants server instructions,
and keeps the first refresh token it receives.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from oauth import OAuthProvider
from persistence import JsonFileStore


HOST = {"host": "reliquary.test", "x-forwarded-proto": "https"}
GEMINI_URL = "https://reliquary.test/gemini/mcp"
GOOGLE_REDIRECT = "https://oauth-redirect.googleusercontent.com/r/some-app"
CLAUDE_REDIRECT = "https://claude.ai/api/mcp/auth_callback"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def _call(app, method, path, *, headers=None, body=b""):
    hdrs = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in {**HOST, **(headers or {})}.items()]
    scope = {"type": "http", "method": method, "path": path, "query_string": b"", "headers": hdrs}
    parts = [body]

    async def receive():
        if parts:
            return {"type": "http.request", "body": parts.pop(0), "more_body": False}
        return {"type": "http.disconnect"}

    out = {"status": None, "headers": {}, "body": b""}

    async def send(message):
        if message["type"] == "http.response.start":
            out["status"] = message["status"]
            out["headers"] = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in message["headers"]}
        elif message["type"] == "http.response.body":
            out["body"] += message.get("body", b"")

    asyncio.run(app(scope, receive, send))
    return out


def _bearer(token):
    return {"authorization": f"Bearer {token}"}


def _rpc(app, path, token, method, params=None):
    message = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    resp = _call(app, "POST", path, headers=_bearer(token), body=json.dumps(message).encode())
    assert resp["status"] == 200, resp
    return json.loads(resp["body"])


def _tool(app, name, arguments=None, *, path="/gemini/mcp", token="gemini-secret"):
    return _rpc(app, path, token, "tools/call", {"name": name, "arguments": arguments or {}})["result"]


def _pkce():
    verifier = "v" * 50
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


@pytest.fixture
def gproxy(make_proxy):
    return make_proxy(gemini_token="gemini-secret")


def _seed(proxy):
    proxy.memory._store["m-1"] = {
        "id": "m-1", "memory": "the dragon logo decision", "metadata": {"title": "Dragon logo"},
        "user_id": proxy.settings.user_id,
    }


def _assert_text_mirrors_structured(result, *, without=()):
    expected = {k: v for k, v in result["structuredContent"].items() if k not in without}
    assert result["content"][0]["type"] == "text"
    assert json.loads(result["content"][0]["text"]) == expected


# --- tools/list ---------------------------------------------------------------

LEAN_READ = {"search", "fetch", "list_domains", "fetch_image", "capabilities"}
LEAN_WRITE = {"add_memory", "delete", "update", "add_image", "delete_image", "propose_update",
              "create_image_upload", "commit_image_upload"}


def test_gemini_tools_list_is_the_lean_surface_without_output_schemas(make_proxy):
    # Gemini ignores structuredContent, so nothing it could trip on is listed:
    # no outputSchema, no MCP Apps _meta, no caller user_id, explicit read-only hints.
    p = make_proxy(gemini_token="gemini-secret", static_tokens=(("ro", "read", "ro-token"),))
    read = _rpc(p, "/gemini/mcp", "ro-token", "tools/list")["result"]["tools"]
    assert {t["name"] for t in read} == LEAN_READ
    write = _rpc(p, "/gemini/mcp", "gemini-secret", "tools/list")["result"]["tools"]
    assert {t["name"] for t in write} == LEAN_READ | LEAN_WRITE
    for tool in read + write:
        assert isinstance(tool["annotations"]["readOnlyHint"], bool), tool["name"]
        assert "outputSchema" not in tool, tool["name"]
        assert "_meta" not in tool, tool["name"]
        assert "user_id" not in tool["inputSchema"].get("properties", {}), tool["name"]


def test_openai_tools_list_keeps_output_schemas(gproxy):
    # The Gemini change must not strip ChatGPT's search/fetch output schemas.
    tools = {t["name"]: t for t in gproxy.mcp_tools_for(gproxy.endpoint_profiles["/openai/mcp"])}
    assert "outputSchema" in tools["search"] and "outputSchema" in tools["fetch"]


# --- every result mirrored as JSON text ---------------------------------------

def test_gemini_results_carry_their_data_as_json_text(gproxy, monkeypatch):
    # "structuredContent is not yet supported": every result's first text block
    # is the JSON of structuredContent, and isError is kept.
    _seed(gproxy)
    cases = [
        ("capabilities", {}, False),
        ("search", {"query": "dragon"}, False),
        ("search", {"query": ""}, True),
        ("fetch", {"id": "missing-id"}, True),
        ("add_memory", {"text": "remember the gate"}, False),
        ("no_such_tool", {}, True),
    ]
    for name, arguments, is_error in cases:
        result = _tool(gproxy, name, arguments)
        assert result["isError"] is is_error, (name, result)
        _assert_text_mirrors_structured(result)
    search = _tool(gproxy, "search", {"query": "dragon"})
    assert search["structuredContent"]["results"][0]["id"] == "m-1"

    async def fail(*args, **kwargs):
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr(gproxy, "handle_search_tool", fail)
    result = _tool(gproxy, "search", {"query": "dragon"})
    assert result["isError"] is True and result["structuredContent"]["error"] == "internal_error"
    _assert_text_mirrors_structured(result)
    assert "synthetic failure" not in result["content"][0]["text"]


def test_gemini_rate_limited_result_is_json_text(make_proxy):
    # A rate-limit refusal must be readable by Gemini too, not only in structuredContent.
    p = make_proxy(gemini_token="gemini-secret", rate_limit_searches=1)
    assert _tool(p, "search", {"query": "x"})["isError"] is False
    limited = _tool(p, "search", {"query": "x"})
    assert limited["isError"] is True
    assert limited["structuredContent"] == {"error": "rate_limited", "category": "read"}
    _assert_text_mirrors_structured(limited)


def test_gemini_fetch_image_text_omits_base64_but_keeps_image_block(gproxy):
    # The image block already carries the bytes; duplicating megabytes of base64
    # into the text would only burn Gemini's context.
    info = gproxy.blobs.put(PNG, mimetype="image/png")
    result = _tool(gproxy, "fetch_image", {"id": info.id})
    assert result["isError"] is False
    assert "image_base64" in result["structuredContent"]
    _assert_text_mirrors_structured(result, without=("image_base64",))
    assert "image_base64" not in json.loads(result["content"][0]["text"])
    assert result["content"][1]["type"] == "image"
    assert result["content"][1]["data"] == base64.b64encode(PNG).decode()


def test_openai_and_claude_results_are_unchanged(gproxy):
    # Gemini's formatting must not leak: ChatGPT keeps JSON only for search/fetch
    # (readable text elsewhere), Claude keeps its readable text everywhere.
    _seed(gproxy)
    search = _tool(gproxy, "search", {"query": "dragon"}, path="/openai/mcp", token="openai-secret")
    assert json.loads(search["content"][0]["text"]) == search["structuredContent"]
    fetch = _tool(gproxy, "fetch", {"id": "m-1"}, path="/openai/mcp", token="openai-secret")
    assert json.loads(fetch["content"][0]["text"]) == fetch["structuredContent"]
    missing = _tool(gproxy, "fetch", {"id": "missing-id"}, path="/openai/mcp", token="openai-secret")
    assert missing["isError"] is True and "structuredContent" not in missing
    caps = _tool(gproxy, "capabilities", path="/openai/mcp", token="openai-secret")
    assert caps["content"][0]["text"].startswith("Reliquary capabilities")
    assert caps["structuredContent"]["rules"]["user_id"] == "not accepted on the OpenAI endpoint"
    unknown = _tool(gproxy, "no_such_tool", path="/openai/mcp", token="openai-secret")
    assert unknown["content"][0]["text"] == "Unknown tool: no_such_tool"

    claude_caps = _tool(gproxy, "reliquary_capabilities", path="/claude/mcp", token="claude-secret")
    assert claude_caps["content"][0]["text"].startswith("Reliquary capabilities")
    claude_search = _tool(gproxy, "reliquary_search", {"query": "dragon"}, path="/claude/mcp", token="claude-secret")
    with pytest.raises(json.JSONDecodeError):
        json.loads(claude_search["content"][0]["text"])


def test_gemini_capabilities_does_not_call_itself_openai(gproxy):
    caps = _tool(gproxy, "capabilities")["structuredContent"]
    assert caps["endpoint"] == "gemini"
    assert "OpenAI" not in caps["rules"]["user_id"]
    assert "search" in caps["tools"] and "add_memory" in caps["tools"]


# --- initialize ---------------------------------------------------------------

def _initialize(app, path, token, version):
    params = {"protocolVersion": version, "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}
    message = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": params}
    resp = _call(app, "POST", path, headers=_bearer(token), body=json.dumps(message).encode())
    assert resp["status"] == 200
    return resp, json.loads(resp["body"])["result"]


def test_gemini_initialize_carries_instructions(gproxy):
    # Gemini warns about servers without instructions; the others stay as they were.
    _, result = _initialize(gproxy, "/gemini/mcp", "gemini-secret", "2025-06-18")
    assert result["serverInfo"]["name"] == "reliquary-gemini"
    assert "`search`" in result["instructions"] and "`propose_update`" in result["instructions"]
    for path, token in (("/claude/mcp", "claude-secret"), ("/openai/mcp", "openai-secret")):
        assert "instructions" not in _initialize(gproxy, path, token, "2025-06-18")[1]


@pytest.mark.parametrize("path,token", [
    ("/gemini/mcp", "gemini-secret"), ("/openai/mcp", "openai-secret"), ("/claude/mcp", "claude-secret"),
])
def test_initialize_negotiates_2025_11_25(gproxy, path, token):
    # Gemini speaks MCP up to 2025-11-25 and expects the server to negotiate it.
    resp, result = _initialize(gproxy, path, token, "2025-11-25")
    assert result["protocolVersion"] == "2025-11-25"
    assert resp["headers"]["mcp-protocol-version"] == "2025-11-25"
    _, fallback = _initialize(gproxy, path, token, "2099-01-01")
    assert fallback["protocolVersion"] == "2025-06-18"


# --- authentication -------------------------------------------------------------

def test_gemini_unauthenticated_points_at_its_own_resource_metadata(gproxy):
    # Gemini discovers OAuth from the 401 (RFC 9728): the metadata must name /gemini/mcp.
    resp = _call(gproxy, "POST", "/gemini/mcp", body=b'{"jsonrpc":"2.0","id":1,"method":"ping"}')
    assert resp["status"] == 401
    metadata_url = "https://reliquary.test/.well-known/oauth-protected-resource/gemini/mcp"
    assert f'resource_metadata="{metadata_url}"' in resp["headers"]["www-authenticate"]
    doc = _call(gproxy, "GET", "/.well-known/oauth-protected-resource/gemini/mcp")
    assert doc["status"] == 200
    assert json.loads(doc["body"])["resource"].endswith("/gemini/mcp")


def test_gemini_static_token_is_scoped_to_its_endpoint(gproxy):
    # One leaked connector token must not open the other endpoints.
    profiles = gproxy.endpoint_profiles
    assert gproxy.resolve_scope(profiles["/gemini/mcp"], _bearer("gemini-secret")) == "write"
    assert gproxy.resolve_scope(profiles["/claude/mcp"], _bearer("gemini-secret")) is None
    assert gproxy.resolve_scope(profiles["/openai/mcp"], _bearer("gemini-secret")) is None
    assert _call(gproxy, "POST", "/claude/mcp", headers=_bearer("gemini-secret"),
                 body=b'{"jsonrpc":"2.0","id":1,"method":"ping"}')["status"] == 401


def test_gemini_write_ignores_caller_user_id(gproxy):
    # A chat assistant has no business choosing whose memory it writes.
    result = _tool(gproxy, "add_memory", {"text": "a durable fact", "user_id": "someone_else"})
    assert result["isError"] is False
    stored = [r for r in gproxy.memory._store.values() if r["memory"] == "a durable fact"]
    assert [r["user_id"] for r in stored] == [gproxy.settings.user_id]


def test_gemini_calls_are_metered_and_audited_as_gemini(make_proxy, tmp_path):
    audit_path = tmp_path / "audit.jsonl"
    p = make_proxy(gemini_token="gemini-secret", audit_log_path=str(audit_path))
    profile = p.endpoint_profiles["/gemini/mcp"]
    assert p._metric_tool_name(profile, "add_memory") == "add_memory"
    assert p._metric_tool_name(profile, "reliquary_add_memory") == "unknown"
    assert _tool(p, "add_memory", {"text": "audited"})["isError"] is False
    entry = json.loads(audit_path.read_text().splitlines()[-1])
    assert entry["endpoint"] == "gemini" and entry["action"] == "add_memory"


# --- upload slots -----------------------------------------------------------------

def test_gemini_upload_slot_is_bound_to_the_gemini_endpoint(gproxy):
    # A slot minted by Gemini must not become a door for another endpoint's credential.
    created = _tool(gproxy, "create_image_upload", {"mimetype": "image/png"})
    upload_id = created["structuredContent"]["upload_id"]
    assert gproxy.pending_uploads[upload_id].profile == "gemini"
    path = f"/uploads/{upload_id}"
    for token in ("claude-secret", "openai-secret"):
        resp = _call(gproxy, "POST", path, headers={**_bearer(token), "content-type": "image/png"}, body=PNG)
        assert resp["status"] == 401, token
    assert gproxy.pending_uploads[upload_id].blob_id is None
    ok = _call(gproxy, "POST", path, headers={**_bearer("gemini-secret"), "content-type": "image/png"}, body=PNG)
    assert ok["status"] == 201

    commit = {"upload_id": upload_id, "caption": "gate sketch"}
    assert _tool(gproxy, "commit_image_upload", commit, path="/openai/mcp", token="openai-secret")[
        "structuredContent"]["error"] == "forbidden_endpoint"
    assert _tool(gproxy, "reliquary_commit_image_upload", commit, path="/claude/mcp", token="claude-secret")[
        "structuredContent"]["error"] == "forbidden_endpoint"
    done = _tool(gproxy, "commit_image_upload", commit)
    assert done["isError"] is False, done
    _assert_text_mirrors_structured(done)


# --- OAuth: Google keeps the first refresh token ----------------------------------

def _authorize(app, redirect_uri, *, resource=GEMINI_URL, client_id="gemini-client"):
    verifier, challenge = _pkce()
    form = {"response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri,
            "code_challenge": challenge, "code_challenge_method": "S256", "state": "s",
            "scope": "read write", "resource": resource, "bearer_token": "claude-secret"}
    resp = _call(app, "POST", "/oauth/authorize", body=urlencode(form).encode())
    assert resp["status"] == 302, resp
    code = parse_qs(urlsplit(resp["headers"]["location"]).query)["code"][0]
    token = _call(app, "POST", "/oauth/token", body=urlencode({
        "grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
        "client_id": client_id, "code_verifier": verifier,
    }).encode())
    assert token["status"] == 200, token
    return json.loads(token["body"])


def _refresh(app, refresh_token, client_id="gemini-client"):
    resp = _call(app, "POST", "/oauth/token", body=urlencode({
        "grant_type": "refresh_token", "refresh_token": refresh_token, "client_id": client_id,
    }).encode())
    return resp["status"], json.loads(resp["body"])


def _ping(app, path, token):
    return _call(app, "POST", path, headers=_bearer(token),
                 body=b'{"jsonrpc":"2.0","id":1,"method":"ping"}')["status"]


def test_google_refresh_token_does_not_rotate(gproxy):
    # Google stores only the first refresh token: refreshing must keep returning
    # it and keep accepting it, or the Gemini connection dies at its second refresh.
    grant = _authorize(gproxy, GOOGLE_REDIRECT)
    original = grant["refresh_token"]
    assert _ping(gproxy, "/gemini/mcp", grant["access_token"]) == 200
    # RFC 8707: a token bound to the Gemini URL opens nothing else.
    assert _ping(gproxy, "/claude/mcp", grant["access_token"]) == 401
    assert _ping(gproxy, "/openai/mcp", grant["access_token"]) == 401

    seen = {grant["access_token"]}
    for _ in range(2):
        status, body = _refresh(gproxy, original)
        assert status == 200, body
        assert body["refresh_token"] == original
        assert body["access_token"] not in seen
        seen.add(body["access_token"])
        assert _ping(gproxy, "/gemini/mcp", body["access_token"]) == 200

    assert _call(gproxy, "POST", "/oauth/revoke", body=urlencode({"token": original}).encode())["status"] == 200
    for access in seen:
        assert _ping(gproxy, "/gemini/mcp", access) == 401
    assert _refresh(gproxy, original)[0] == 400


def test_claude_refresh_token_still_rotates_with_replay_detection(gproxy):
    # Control: every other client keeps rotation, and a replayed refresh token
    # still revokes the whole grant.
    grant = _authorize(gproxy, CLAUDE_REDIRECT, resource="https://reliquary.test/claude/mcp")
    original = grant["refresh_token"]
    status, first = _refresh(gproxy, original)
    assert status == 200 and first["refresh_token"] != original
    status, replay = _refresh(gproxy, original)
    assert status == 400 and replay["error"] == "invalid_grant"
    assert _refresh(gproxy, first["refresh_token"])[0] == 400  # family revoked
    assert _ping(gproxy, "/claude/mcp", first["access_token"]) == 401


def _provider(tmp_path):
    return OAuthProvider(
        master_token="MASTER", mcp_resource_path="/claude/mcp",
        token_store=JsonFileStore(str(tmp_path / "at.json")),
        refresh_token_store=JsonFileStore(str(tmp_path / "rt.json")),
    )


def _code_grant(provider, redirect_uri):
    verifier, challenge = _pkce()
    code = provider.issue_code({"client_id": "c", "redirect_uri": redirect_uri, "code_challenge": challenge,
                                "code_challenge_method": "S256", "scope": "write"})
    response, error = provider.exchange_code({"grant_type": "authorization_code", "code": code,
                                              "redirect_uri": redirect_uri, "client_id": "c",
                                              "code_verifier": verifier})
    assert error is None
    return response


def test_non_rotating_flag_survives_restart(tmp_path):
    # A redeploy must not turn Gemini's refresh token back into a rotating one.
    original = _code_grant(_provider(tmp_path), GOOGLE_REDIRECT)["refresh_token"]
    restarted = _provider(tmp_path)
    for _ in range(2):
        response, error = restarted.exchange_code({"grant_type": "refresh_token", "refresh_token": original})
        assert error is None and response["refresh_token"] == original
        assert restarted.verify_access_token(response["access_token"])


def test_state_file_without_rotating_key_loads_as_rotating(tmp_path):
    # Refresh tokens persisted by 0.5.x carry no flag; they must keep rotating.
    original = _code_grant(_provider(tmp_path), CLAUDE_REDIRECT)["refresh_token"]
    rt = tmp_path / "rt.json"
    data = json.loads(rt.read_text())
    for entry in data.values():
        entry.pop("rotating", None)
    rt.write_text(json.dumps(data))
    restarted = _provider(tmp_path)
    response, error = restarted.exchange_code({"grant_type": "refresh_token", "refresh_token": original})
    assert error is None and response["refresh_token"] != original
    _, replay = restarted.exchange_code({"grant_type": "refresh_token", "refresh_token": original})
    assert replay[1] == "invalid_grant"
