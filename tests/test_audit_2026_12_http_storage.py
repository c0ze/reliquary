"""Regression cases from the December 2026 HTTP/storage audit."""

from __future__ import annotations

import asyncio
import gzip
import json
import os
import socket
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

from blobs import BlobStore  # noqa: E402
from compiled import PageInfo, PageRegistry  # noqa: E402

CLAUDE = {"authorization": "Bearer claude-secret"}
PNG = b"\x89PNG\r\n\x1a\n" + b"audit"


def _call(app, method, path, *, headers=None, body=b""):
    """Drive the ASGI app directly and keep every message it sends."""
    hdrs = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in (headers or {}).items()]
    scope = {"type": "http", "method": method, "path": path, "query_string": b"", "headers": hdrs}
    parts = [body]

    async def receive():
        if parts:
            return {"type": "http.request", "body": parts.pop(0), "more_body": False}
        return {"type": "http.disconnect"}

    messages: list[dict] = []

    async def send(message):
        messages.append(message)

    asyncio.run(app(scope, receive, send))
    starts = [m for m in messages if m["type"] == "http.response.start"]
    return {
        "starts": len(starts),
        "status": starts[0]["status"] if starts else None,
        "headers": {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in starts[0]["headers"]} if starts else {},
        "body": b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body"),
    }


# --- 1. a lone UTF-16 surrogate must not break a response ---------------------
# JSON escapes such as "\ud83d" (a model truncating an emoji) decode to a lone
# surrogate that strict UTF-8 cannot encode. The response must still be one
# well-formed message, or the client retries a write that already committed.


def test_surrogate_in_add_memory_title_answers_once_so_the_client_does_not_retry_the_write(proxy, fake_memory):
    body = (b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"reliquary_add_memory",'
            b'"arguments":{"text":"plain","title":"cut \\ud83d"}}}')
    resp = _call(proxy, "POST", "/claude/mcp", headers=CLAUDE, body=body)
    assert resp["starts"] == 1
    assert resp["status"] == 200
    message = json.loads(resp["body"])
    assert message["id"] == 1 and "result" in message
    assert not message["result"].get("isError")
    assert len(fake_memory._store) == 1


def test_surrogate_echoed_by_a_tool_error_answers_one_well_formed_response(proxy):
    body = (b'{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"reliquary_fetch",'
            b'"arguments":{"id":"\\ud83d"}}}')
    resp = _call(proxy, "POST", "/claude/mcp", headers=CLAUDE, body=body)
    assert resp["starts"] == 1
    assert resp["status"] == 200
    assert json.loads(resp["body"])["id"] == 2


def test_surrogate_client_name_on_unauthenticated_register_is_not_a_500(proxy):
    # Reachable without credentials: a 500 here logs a traceback per request.
    body = b'{"redirect_uris":["https://c.example/cb"],"client_name":"\\ud83d"}'
    resp = _call(proxy, "POST", "/oauth/register", body=body)
    assert resp["starts"] == 1
    assert resp["status"] in (201, 400)
    json.loads(resp["body"])


def test_send_json_builds_the_body_before_the_start(monkeypatch):
    # Any future encoding error must surface before a 200 start is on the wire,
    # so the top-level handler can still send its single 500.
    import server

    def boom(data):
        raise UnicodeEncodeError("utf-8", "x", 0, 1, "test")

    monkeypatch.setattr(server, "json_dumps", boom)
    sent: list[dict] = []

    async def send(message):
        sent.append(message)

    with pytest.raises(UnicodeEncodeError):
        asyncio.run(server.ReliquaryChatProxy.send_json(send, 200, {"a": 1}))
    assert sent == []


# --- 2. the /v1 relay must not label decoded bytes as compressed ---------------
# httpx asks upstream for gzip and hands back decoded bytes; forwarding the
# upstream Content-Encoding makes the client try to gunzip plain JSON.


def _gzip_upstream(raw: bytes, content_type: str):
    def respond(request):
        return httpx.Response(200, content=gzip.compress(raw),
                              headers={"content-type": content_type, "content-encoding": "gzip"})
    return httpx.AsyncClient(transport=httpx.MockTransport(respond))


def test_passthrough_drops_content_encoding_of_the_body_httpx_decoded(make_proxy):
    raw = b'{"data":[]}'
    p = make_proxy(upstream_base_url="http://upstream.example/v1")
    p.client = _gzip_upstream(raw, "application/json")
    resp = _call(p, "GET", "/v1/models", headers=CLAUDE)
    assert resp["status"] == 200
    assert resp["body"] == raw
    assert "content-encoding" not in resp["headers"]


def test_streaming_chat_drops_content_encoding_of_the_body_httpx_decoded(make_proxy, monkeypatch):
    raw = b'data: {"choices":[{"delta":{"content":"hi"}}]}\n\ndata: [DONE]\n\n'
    p = make_proxy(upstream_base_url="http://upstream.example/v1")
    p.client = _gzip_upstream(raw, "text/event-stream")

    async def no_hits(*args, **kwargs):
        return []

    monkeypatch.setattr(p, "search_memories", no_hits)
    body = json.dumps({"model": "m", "stream": True, "messages": [{"role": "user", "content": "hello"}]}).encode()
    resp = _call(p, "POST", "/v1/chat/completions", headers=CLAUDE, body=body)
    assert resp["status"] == 200
    assert resp["body"] == raw
    assert "content-encoding" not in resp["headers"]


# --- 3. ping answers the empty result the MCP spec defines ---------------------


def test_ping_result_is_empty_because_sdk_clients_reject_extra_keys(proxy):
    # The TypeScript MCP SDK validates ping with a strict empty schema: any key
    # makes client.ping() throw on hosts that ping for keepalive.
    resp = _call(proxy, "POST", "/claude/mcp", headers=CLAUDE,
                 body=json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}).encode())
    assert resp["status"] == 200
    assert json.loads(resp["body"])["result"] == {}


# --- 4. URL ingest never inflates a compressed body -----------------------------
# The size cap counts the bytes we hold; a decoder inflating a nested gzip chunk
# allocates gigabytes before any count runs.


def _public_dns(monkeypatch):
    def resolve(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", port or 443))]
    monkeypatch.setattr(socket, "getaddrinfo", resolve)


class _CountingStream(httpx.AsyncByteStream):
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.yielded = 0

    async def __aiter__(self):
        for start in range(0, len(self.data), 1024):
            chunk = self.data[start:start + 1024]
            self.yielded += len(chunk)
            yield chunk


def test_compressed_image_response_is_refused_without_inflating_it(make_proxy, monkeypatch):
    _public_dns(monkeypatch)
    p = make_proxy(blob_max_bytes=1024 * 1024)
    bomb = gzip.compress(b"\0" * (8 * 1024 * 1024))  # ~8 KiB on the wire, 8 MiB inflated
    stream = _CountingStream(bomb)
    requests = []
    inflated = []
    real_decode = httpx._decoders.GZipDecoder.decode

    def counting_decode(self, data):
        out = real_decode(self, data)
        inflated.append(len(out))
        return out

    monkeypatch.setattr(httpx._decoders.GZipDecoder, "decode", counting_decode)

    def respond(request):
        requests.append(request)
        return httpx.Response(200, headers={"content-type": "image/png", "content-encoding": "gzip"}, stream=stream)

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            monkeypatch.setattr(p, "image_client", client)
            return await p._fetch_image_from_url("https://example.com/bomb.png")

    result = asyncio.run(scenario())
    assert isinstance(result, dict) and result["isError"]
    assert result["structuredContent"]["error"] == "fetch_failed"
    assert stream.yielded <= len(bomb)  # at most the raw bytes were read
    assert sum(inflated) == 0  # and none of them were decompressed
    assert requests[0].headers["accept-encoding"] == "identity"


def test_plain_image_url_still_stores_and_asks_for_identity(make_proxy, monkeypatch):
    _public_dns(monkeypatch)
    p = make_proxy()
    requests = []

    def respond(request):
        requests.append(request)
        # stream=, as from a network transport (content= is pre-read and has no raw stream).
        return httpx.Response(200, stream=httpx.ByteStream(PNG), headers={"content-type": "image/png"})

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            monkeypatch.setattr(p, "image_client", client)
            return await p.handle_add_image_tool({"caption": "a picture", "source_url": "https://example.com/a.png"})

    result = asyncio.run(scenario())
    assert not result["isError"], result
    blob_id = result["structuredContent"]["blob_id"]
    assert p.blobs.get(blob_id)[0] == PNG
    assert requests[0].headers["accept-encoding"] == "identity"
    # SSRF pinning is unchanged: connect to the validated IP, keep Host and SNI.
    assert requests[0].url.host == "93.184.216.34"
    assert requests[0].headers["host"] == "example.com"
    assert requests[0].extensions["sni_hostname"] == "example.com"


# --- 5. an interrupted page delete must never release bytes another page holds ---


def _registry_with_shared_blob(tmp_path):
    blobs = BlobStore(blob_dir=str(tmp_path / "blobs"), signing_key=b"k", max_bytes=0)
    reg = PageRegistry(registry_dir=str(tmp_path / "reg"), blobs=blobs)
    first = reg.put_revision("first", "shared body", {"title": "First"})
    # A second page referencing the same revision bytes, holding its own reference.
    blobs.put(blobs.get(first.current_blob)[0], mimetype="text/markdown")
    reg._save(PageInfo(slug="second", current_blob=first.current_blob))
    assert blobs.info(first.current_blob).ref_count == 2
    return reg, blobs, first.current_blob


def test_failed_registry_removal_releases_nothing_so_a_retry_cannot_double_release(tmp_path, monkeypatch):
    import compiled

    reg, blobs, blob = _registry_with_shared_blob(tmp_path)
    target = reg._path("first")
    original = os.remove

    def fail_registry(path):
        if str(path) == target:
            raise OSError("simulated failure removing the registry entry")
        return original(path)

    monkeypatch.setattr(compiled.os, "remove", fail_registry)
    with pytest.raises(OSError):
        reg.delete("first")
    monkeypatch.setattr(compiled.os, "remove", original)
    assert blobs.info(blob).ref_count == 2  # nothing released

    assert reg.delete("first") is not None
    assert reg.read_body("second") is not None  # the other page still has its bytes
    assert blobs.info(blob).ref_count == 1  # exactly the reference that remains


def test_interruption_after_registry_removal_only_leaks_and_retry_finds_no_page(tmp_path, monkeypatch):
    reg, blobs, blob = _registry_with_shared_blob(tmp_path)

    class Crash(BaseException):
        pass

    def die(*args, **kwargs):
        raise Crash()

    monkeypatch.setattr(blobs, "delete", die)
    with pytest.raises(Crash):
        reg.delete("first")
    monkeypatch.undo()
    assert reg.get("first") is None  # a retry finds no page to release again
    assert reg.delete("first") is None
    assert reg.read_body("second") is not None
    assert blobs.info(blob).ref_count == 2  # a leaked reference, never a lost one
