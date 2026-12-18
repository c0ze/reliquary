"""The mem0ai 2.0.20 bump, against the real library on embedded Qdrant.

Two Mem0 behaviours changed under Reliquary's feet:

- ``update()`` merges the given metadata into the stored payload (2.0.4
  replaced it). Every Reliquary caller passes the record's complete metadata,
  so a key it leaves out (a field dropped from a corpus record, a forged
  ``import_record_id`` the update tool removes) must not survive.
- ``search()`` and ``get_all()`` hide a record whose payload holds a past
  ``expiration_date``. Reliquary has no expiry; a caller or corpus field of
  that name must not make a record unreachable to search, the lexical
  fallback or the importer's index (which would then add a duplicate).
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPT = r"""
import hashlib, json, os, sys, asyncio
d = sys.argv[1]
sys.path.insert(0, sys.argv[2])
from server import ProxySettings, ReliquaryChatProxy
from ingest import existing_import_index, ingest_records

def embed(text, memory_action=None):
    digest = hashlib.sha256(str(text).encode()).digest()
    return [(b - 127.5) / 127.5 for b in digest[:8]]

cfg = os.path.join(d, "config.json")
with open(cfg, "w") as fh:
    json.dump({
        "vector_store": {"provider": "qdrant", "config": {"path": os.path.join(d, "qdrant"), "on_disk": True,
                                                           "collection_name": "reliquary", "embedding_model_dims": 8}},
        "embedder": {"provider": "openai", "config": {"model": "text-embedding-3-small", "embedding_dims": 8}},
        "history_db_path": os.path.join(d, "history.db"),
    }, fh)
proxy = ReliquaryChatProxy(ProxySettings(config_path=cfg, user_id="my_lord", claude_token="t",
                                         blob_dir=os.path.join(d, "blobs"), compiled_dir=os.path.join(d, "compiled"),
                                         native_hybrid="off"))
mem = proxy.memory
mem.embedding_model.embed = embed
proxy.compiled_memory.embedding_model.embed = embed
profile = proxy.endpoint_profiles[proxy.settings.claude_mcp_path]

def call(name, args):
    return asyncio.run(proxy.call_mcp_tool(profile, name, args, can_write=True))

def payload(memory_id):
    store = mem.vector_store
    return store.client.retrieve(store.collection_name, [memory_id], with_payload=True)[0].payload

out = {}

# Importer: a field dropped from a corpus record is dropped from the vector.
ingest_records(mem, [{"id": "r1", "text": "the nas backs up nightly", "metadata": {"domain": "infra", "topic": "nas"}}],
               user_id="my_lord")
ingest_records(mem, [{"id": "r1", "text": "the nas backs up hourly", "metadata": {"domain": "infra"}}],
               user_id="my_lord")
(rid,) = [r["id"] for r in mem.get_all(filters={"user_id": "my_lord"}, top_k=100, show_expired=True)["results"]]
out["ingest_topic_after"] = payload(rid).get("topic", "<absent>")

# Update tool: a forged import_record_id on a user-write is removed, as the tool says.
forged = mem.add("a forged note", user_id="my_lord", infer=False,
                 metadata={"source_group": "user-write", "title": "Forged", "import_record_id": "r9"})["results"][0]["id"]
result = call("reliquary_update", {"id": forged, "text": "a forged note, edited"})
out["update_error"] = result.get("isError")
out["update_import_id_after"] = payload(forged).get("import_record_id", "<absent>")
out["update_title_after"] = payload(forged).get("title")
out["update_owner_after"] = payload(forged).get("user_id")

# A past expiration_date in metadata hides nothing.
added = call("reliquary_add_memory", {"text": "drawer ZQX-4471-TOKEN holds the spare key", "title": "Key",
                                      "metadata": {"expiration_date": "2020-01-01"}})
key_id = added["structuredContent"]["ids"][0]
hits = call("reliquary_search", {"query": "drawer ZQX-4471-TOKEN spare key"})["structuredContent"]["results"]
out["search_ids"] = [h["id"] for h in hits]
lexical = asyncio.run(proxy.live_lexical_matches("ZQX-4471-TOKEN", user_id="my_lord", filters=None, limit=10))
out["lexical_ids"] = [h["id"] for h in lexical]
out["key_id"] = key_id
ingest_records(mem, [{"id": "r2", "text": "an expiring corpus record", "metadata": {"expiration_date": "2020-01-01"}}],
               user_id="my_lord")
out["index_has_r2"] = "r2" in existing_import_index(mem, user_id="my_lord")
ingest_records(mem, [{"id": "r2", "text": "an expiring corpus record", "metadata": {"expiration_date": "2020-01-01"}}],
               user_id="my_lord")
out["r2_copies"] = sum(1 for r in mem.get_all(filters={"user_id": "my_lord"}, top_k=100, show_expired=True)["results"]
                       if (r.get("metadata") or {}).get("import_record_id") == "r2")
print("RESULT " + json.dumps(out))
"""


@pytest.fixture(scope="module")
def outcome(tmp_path_factory):
    pytest.importorskip("mem0")
    tmp_path = tmp_path_factory.mktemp("mem0")
    app_dir = str(Path(__file__).resolve().parents[1] / "app")
    env = dict(os.environ, MEM0_TELEMETRY="False", MEM0_DIR=str(tmp_path / "mem0home"),
               OPENAI_API_KEY="sk-not-used", HOME=str(tmp_path))
    done = subprocess.run([sys.executable, "-c", _SCRIPT, str(tmp_path), app_dir],
                          env=env, capture_output=True, text=True, timeout=180)
    assert done.returncode == 0, done.stderr[-3000:]
    line = next(line for line in done.stdout.splitlines() if line.startswith("RESULT "))
    return json.loads(line[len("RESULT "):])


def test_reimport_drops_a_metadata_field_the_corpus_dropped(outcome):
    # A stale topic would keep the record under topic filters and the page fan-out.
    assert outcome["ingest_topic_after"] == "<absent>"


def test_update_tool_removes_a_forged_import_id_and_keeps_the_rest(outcome):
    assert not outcome["update_error"]
    assert outcome["update_import_id_after"] == "<absent>"
    assert outcome["update_title_after"] == "Forged"
    assert outcome["update_owner_after"] == "my_lord"


def test_an_expiration_date_in_metadata_hides_nothing(outcome):
    assert outcome["key_id"] in outcome["search_ids"]
    assert outcome["key_id"] in outcome["lexical_ids"]
    assert outcome["index_has_r2"]
    assert outcome["r2_copies"] == 1  # a hidden record would be imported again
