"""Regression cases from the December 2026 audit: MCP write and read tools.

Caller metadata must never carry Mem0's ownership/scoping keys (one in an
update orphans or re-homes the record), add_memory must not claim a write that
stored nothing, a numeric id is a miss rather than a backend outage, and
fetch_image must attach an image content block only for real inline images.
"""

import asyncio
import base64
import json
import uuid

import httpx
import pytest

from conftest import FakeMemory
from metadata_policy import clean_caller_metadata


PNG = b"\x89PNG\r\n\x1a\n" + b"december-audit"
# mem0 keeps the stored owner on update only `if "user_id" not in new_metadata`
# (likewise agent_id/run_id/role), and promotes all five out of the payload.
ENTITY_KEYS = ("user_id", "agent_id", "run_id", "actor_id", "role")


def run(coro):
    return asyncio.run(coro)


def _profile(proxy, endpoint):
    return proxy.endpoint_profiles[getattr(proxy.settings, f"{endpoint}_mcp_path")]


def call(proxy, endpoint, name, arguments, *, can_write=True):
    return run(proxy.call_mcp_tool(_profile(proxy, endpoint), name, arguments, can_write=can_write))


def _payload(result):
    return result.get("structuredContent") or json.loads(result["content"][0]["text"])


class RecordingMemory(FakeMemory):
    """FakeMemory that remembers what each write handed to the backend."""

    def __init__(self, *, add_results=None):
        super().__init__()
        self.writes: list[tuple[str, dict, bool]] = []
        self.add_results = add_results  # None: store normally; a list: return {"results": it}

    def add(self, text, *, user_id=None, metadata=None, infer=False, **kw):
        self.writes.append(("add", dict(metadata or {}), infer))
        if self.add_results is not None:
            return {"results": self.add_results}
        return super().add(text, user_id=user_id, metadata=metadata, infer=infer, **kw)

    def update(self, memory_id, data, metadata=None):
        self.writes.append(("update", dict(metadata or {}), False))
        return super().update(memory_id, data, metadata=metadata)


# --- 1. caller metadata cannot carry Mem0 entity keys --------------------------

def _forged_entities():
    return {"user_id": None, "agent_id": "someone", "run_id": "r1", "actor_id": "eve", "role": "assistant"}


def test_clean_caller_metadata_drops_mem0_entity_keys():
    # Any of these in the metadata handed to mem0 changes who owns the record.
    cleaned = clean_caller_metadata({**_forged_entities(), "mood": "ok"})
    assert cleaned == {"mood": "ok"}


def _uploaded_slot(proxy):
    slot = proxy.handle_create_image_upload_tool({}, profile=_profile(proxy, "claude"))["structuredContent"]

    async def post():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=proxy), base_url="http://test") as client:
            response = await client.post(slot["upload_url"], content=PNG,
                                         headers={"authorization": "Bearer claude-secret"})
            assert response.status_code == 201, response.text
    run(post())
    return slot


def test_no_write_path_hands_caller_entity_keys_to_the_backend(make_proxy):
    # mem0 treats user_id/agent_id/run_id in metadata as the record's scope:
    # {"user_id": null} on update orphans the record, another value re-homes it.
    memory = RecordingMemory()
    proxy = make_proxy(memory=memory)
    forged = {**_forged_entities(), "mood": "ok"}
    added = call(proxy, "claude", "reliquary_add_memory", {"text": "plain note", "metadata": forged})
    mid = added["structuredContent"]["ids"][0]
    assert not call(proxy, "claude", "reliquary_update",
                    {"id": mid, "text": "plain note v2", "metadata": forged})["isError"]
    assert not call(proxy, "claude", "reliquary_add_image",
                    {"image_base64": base64.b64encode(PNG).decode(), "caption": "photo",
                     "metadata": forged})["isError"]
    slot = _uploaded_slot(proxy)
    committed = call(proxy, "claude", "reliquary_commit_image_upload",
                     {"upload_id": slot["upload_id"], "caption": "door", "metadata": forged})
    assert not committed["isError"], committed["content"][0]["text"]
    assert not call(proxy, "claude", "reliquary_propose_update",
                    {"target_id": mid, "reason": "typo", "metadata": forged})["isError"]
    assert {kind for kind, _meta, _infer in memory.writes} == {"add", "update"}
    assert len(memory.writes) == 5
    for kind, metadata, _infer in memory.writes:
        assert not set(ENTITY_KEYS) & set(metadata), (kind, metadata)
        if kind != "add" or metadata.get("kind") != "correction":
            assert metadata["mood"] == "ok"
    # Still owned by the default user: the default search finds the update.
    hits = call(proxy, "claude", "reliquary_search", {"query": "plain note"})["structuredContent"]["results"]
    assert mid in [hit["id"] for hit in hits]


# --- 2. add_memory never reports a write that stored nothing -----------------

@pytest.mark.parametrize("value", ["false", "true", "0", 1, None])
def test_add_memory_infers_only_for_a_json_true(make_proxy, value):
    # A string "false" used to switch inference on (bool("false") is True), so
    # the text went through LLM extraction instead of being stored verbatim.
    memory = RecordingMemory()
    proxy = make_proxy(memory=memory)
    result = call(proxy, "claude", "reliquary_add_memory", {"text": "keep this verbatim", "infer": value})
    assert not result["isError"]
    assert memory.writes[-1][2] is False
    assert result["structuredContent"]["infer"] is False


def test_add_memory_with_json_true_still_infers(make_proxy):
    memory = RecordingMemory()
    proxy = make_proxy(memory=memory)
    call(proxy, "claude", "reliquary_add_memory", {"text": "I like tea", "infer": True})
    assert memory.writes[-1][2] is True


@pytest.mark.parametrize("endpoint,tool", [("claude", "reliquary_add_memory"), ("openai", "add_memory")])
def test_add_memory_that_stores_nothing_is_an_error(make_proxy, endpoint, tool):
    # mem0 inference can extract no fact; answering "Stored memory" makes the
    # model tell the user something was remembered when nothing was written.
    proxy = make_proxy(memory=RecordingMemory(add_results=[]))
    result = call(proxy, endpoint, tool, {"text": "hello there", "infer": True})
    assert result["isError"] is True
    assert result["structuredContent"]["error"] == "nothing_stored"
    text = result["content"][0]["text"]
    assert "Stored memory" not in text
    assert "nothing was stored" in text.lower()
    assert "infer" in text


def test_add_memory_verbatim_that_stores_nothing_does_not_suggest_infer(make_proxy):
    proxy = make_proxy(memory=RecordingMemory(add_results=[]))
    result = call(proxy, "claude", "reliquary_add_memory", {"text": "hello there"})
    assert result["isError"] is True
    assert result["structuredContent"]["error"] == "nothing_stored"
    assert "infer" not in result["content"][0]["text"]


@pytest.mark.parametrize("endpoint,tool", [("claude", "reliquary_propose_update"), ("openai", "propose_update")])
def test_propose_update_that_stores_nothing_is_an_error(make_proxy, endpoint, tool):
    # "Filed correction" with no id means the correction does not exist.
    memory = RecordingMemory()
    proxy = make_proxy(memory=memory)
    target = call(proxy, "claude", "reliquary_add_memory", {"text": "door code 1234"})["structuredContent"]["ids"][0]
    memory.add_results = []
    result = call(proxy, endpoint, tool, {"target_id": target, "reason": "code changed"})
    assert result["isError"] is True
    assert result["structuredContent"]["error"] == "nothing_stored"
    assert "Filed correction" not in result["content"][0]["text"]


# --- 3. a non-UUID id (digits included) is a miss, not an outage --------------

class QdrantLikeMemory(FakeMemory):
    """The Qdrant server rejects every point id that is not a UUID (mem0 sends
    ids as strings, so "12345" too); ``down`` makes every lookup fail."""

    down = False

    def get(self, memory_id):
        if self.down:
            raise ConnectionError("qdrant unreachable")
        try:
            uuid.UUID(memory_id)
        except ValueError:
            raise RuntimeError(f"Unexpected Response: 400 (Bad Request) bad id {memory_id!r}") from None
        return super().get(memory_id)


@pytest.mark.parametrize("endpoint,tool,arguments", [
    ("claude", "reliquary_fetch", {"id": "12345"}),
    ("openai", "fetch", {"id": "12345"}),
    ("claude", "reliquary_delete", {"id": "12345"}),
    ("claude", "reliquary_update", {"id": "12345", "text": "x"}),
    ("openai", "propose_update", {"target_id": "12345", "reason": "x"}),
])
def test_numeric_id_is_not_found_not_backend_unavailable(make_proxy, endpoint, tool, arguments):
    # A model passing a result index ("12345") was told to "retry shortly".
    proxy = make_proxy(memory=QdrantLikeMemory())
    result = call(proxy, endpoint, tool, arguments)
    assert result["isError"] is True
    assert _payload(result)["error"] == "not_found"


@pytest.mark.parametrize("endpoint,tool", [("claude", "reliquary_fetch"), ("openai", "fetch")])
def test_uuid_lookup_that_raises_is_still_backend_unavailable(make_proxy, endpoint, tool):
    memory = QdrantLikeMemory()
    memory.down = True
    proxy = make_proxy(memory=memory)
    result = call(proxy, endpoint, tool, {"id": str(uuid.uuid4())})
    assert result["isError"] is True
    assert _payload(result)["error"] == "backend_unavailable"


# --- 4. fetch_image attaches image blocks only for inline-safe images --------

@pytest.mark.parametrize("endpoint,tool", [("claude", "reliquary_fetch_image"), ("openai", "fetch_image")])
def test_fetch_image_of_a_page_revision_has_no_image_block(proxy, endpoint, tool):
    # Hosts forward MCP image blocks to a model API that accepts only
    # png/jpeg/gif/webp; a text/markdown image block fails the whole turn.
    call(proxy, "claude", "reliquary_compile_page", {"slug": "notes", "title": "Notes", "markdown": "# hi"})
    revision = call(proxy, "claude", "reliquary_page_history", {"slug": "notes"})["structuredContent"]["revisions"][0]
    result = call(proxy, endpoint, tool, {"id": revision}, can_write=False)
    assert not result["isError"]
    assert [block["type"] for block in result["content"]] == ["text"]
    sc = result["structuredContent"]
    assert "image_base64" not in sc
    assert sc["url"] and sc["mimetype"] == "text/markdown"
    assert "not an inline image" in result["content"][0]["text"]


def test_fetch_image_of_a_png_still_has_an_image_block(proxy):
    blob_id = call(proxy, "claude", "reliquary_add_image",
                   {"image_base64": base64.b64encode(PNG).decode(), "caption": "photo"})["structuredContent"]["blob_id"]
    result = call(proxy, "openai", "fetch_image", {"id": blob_id}, can_write=False)
    blocks = [block for block in result["content"] if block["type"] == "image"]
    assert [block["mimeType"] for block in blocks] == ["image/png"]
    assert base64.b64decode(result["structuredContent"]["image_base64"]) == PNG
