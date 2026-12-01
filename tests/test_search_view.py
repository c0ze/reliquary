"""The search view: an MCP Apps resource (ui://reliquary/search) linked from the
Claude endpoint's reliquary_search, read-only from the view's side."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_audit_2026_11_review_taxonomy_auth import _call, _rpc  # noqa: E402

from server import MCP_APP_MIME, SEARCH_VIEW_URI  # noqa: E402

VIEW_TOOLS = {"reliquary_search", "reliquary_fetch"}
VIEW_HTML = (Path(__file__).resolve().parents[1] / "app" / "ui" / "search.html").read_text()


def _claude_tools(proxy):
    claude = proxy.endpoint_profiles[proxy.settings.claude_mcp_path]
    return {t["name"]: t for t in proxy.mcp_tools_for(claude, can_write=True)}


def test_search_tool_links_view(proxy):
    ui = _claude_tools(proxy)["reliquary_search"]["_meta"]["ui"]
    assert ui["resourceUri"] == SEARCH_VIEW_URI
    assert ui["visibility"] == ["model", "app"]


def test_fetch_tool_app_visible(proxy):
    ui = _claude_tools(proxy)["reliquary_fetch"]["_meta"]["ui"]
    assert ui["visibility"] == ["model", "app"]
    assert "resourceUri" not in ui


def test_other_claude_tools_model_only(proxy):
    # A tool with no _meta.ui defaults to ["model", "app"] in MCP Apps hosts, so
    # every tool the view must not call says "model" alone, writes included.
    for name, tool in _claude_tools(proxy).items():
        if name in VIEW_TOOLS:
            continue
        assert tool["_meta"]["ui"] == {"visibility": ["model"]}, name


def test_openai_tools_have_no_ui_meta(proxy):
    openai = proxy.endpoint_profiles[proxy.settings.openai_mcp_path]
    for tool in proxy.mcp_tools_for(openai, can_write=True):
        assert "_meta" not in tool, tool["name"]


def test_view_resource_listed_and_read(proxy):
    listed = [r for r in proxy.mcp_resources() if r["uri"] == SEARCH_VIEW_URI]
    assert listed and listed[0]["mimeType"] == MCP_APP_MIME == "text/html;profile=mcp-app"
    contents = proxy.read_resource(SEARCH_VIEW_URI)["contents"]
    assert len(contents) == 1
    assert contents[0]["mimeType"] == MCP_APP_MIME
    assert "ui/initialize" in contents[0]["text"]
    assert contents[0]["_meta"]["ui"]["prefersBorder"] is True


def test_view_csp_uses_public_origin(proxy):
    proxy.settings.public_base_url = "https://r.example/sub/"
    csp = proxy.read_resource(SEARCH_VIEW_URI)["contents"][0]["_meta"]["ui"]["csp"]
    assert csp == {"resourceDomains": ["https://r.example"]}


def test_view_csp_without_base_url(proxy):
    assert proxy.settings.public_base_url == ""
    meta = proxy.read_resource(SEARCH_VIEW_URI)["contents"][0]["_meta"]["ui"]
    assert "csp" not in meta


def test_view_resource_via_http(proxy):
    out = _call(proxy, "POST", proxy.settings.claude_mcp_path,
                headers={"authorization": "Bearer claude-secret", "content-type": "application/json"},
                body=_rpc("resources/read", {"uri": SEARCH_VIEW_URI}))
    assert out["status"] == 200
    result = json.loads(out["body"])["result"]
    assert result["contents"][0]["mimeType"] == MCP_APP_MIME


def test_openai_endpoint_offers_no_view(proxy):
    headers = {"authorization": "Bearer openai-secret", "content-type": "application/json"}
    path = proxy.settings.openai_mcp_path
    listed = json.loads(_call(proxy, "POST", path, headers=headers, body=_rpc("resources/list"))["body"])
    uris = [r["uri"] for r in listed["result"]["resources"]]
    assert SEARCH_VIEW_URI not in uris and "reliquary://taxonomy" in uris
    read = json.loads(_call(proxy, "POST", path, headers=headers,
                            body=_rpc("resources/read", {"uri": SEARCH_VIEW_URI}))["body"])
    assert read["error"]["code"] == -32602


# Static guards on the view itself (Review Focus: record text is never parsed
# as HTML; nothing is loaded from outside the resource).

def test_view_never_writes_html():
    assert "innerHTML" not in VIEW_HTML
    assert "outerHTML" not in VIEW_HTML
    assert "insertAdjacentHTML" not in VIEW_HTML
    assert "document.write" not in VIEW_HTML


def test_view_loads_nothing_external():
    assert not re.search(r"""(src|href)\s*=\s*["']https?:""", VIEW_HTML)
    assert "@import" not in VIEW_HTML


def test_view_speaks_the_protocol():
    for method in ("ui/initialize", "ui/notifications/initialized", "ui/notifications/tool-result",
                   "ui/notifications/tool-input", "ui/notifications/host-context-changed",
                   "ui/notifications/size-changed", "tools/call"):
        assert method in VIEW_HTML, method
    # McpUiInitializeRequest names the view appInfo (spec.types.ts), not clientInfo.
    assert "appInfo:" in VIEW_HTML and "clientInfo" not in VIEW_HTML


def test_view_calls_only_read_tools():
    called = set(re.findall(r"""callTool\(\s*["'](\w+)["']""", VIEW_HTML))
    assert called == VIEW_TOOLS


# The view's behaviour, driven in a stub DOM by node (tests/ui/view_behaviour.js):
# the handshake's fields and the async cases Codex's review reproduced.

@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_view_behaviour():
    root = Path(__file__).resolve().parents[1]
    out = subprocess.run(["node", str(root / "tests/ui/view_behaviour.js"), str(root / "app/ui/search.html")],
                         capture_output=True, text=True, timeout=30, check=True).stdout
    cases = {c.pop("case"): c for c in map(json.loads, out.splitlines())}
    assert cases["initialize"]["params"] == {
        "protocolVersion": "2026-01-26",
        "appInfo": {"name": "reliquary-search", "version": "1"},
        "appCapabilities": {"availableDisplayModes": ["inline"]},
    }
    # An older filter's answer arriving last does not replace the newer one.
    assert cases["out_of_order_filter"] == {"shown": ["B-current"], "sub": "1 result · domain=beta"}
    # A failed filtered search can still be cleared and shows no stale count.
    assert cases["filter_error"] == {"cards": 0, "clearHidden": False, "sub": ""}
    # A More page that answers after a filter is dropped.
    assert cases["old_page_after_filter"] == {"shown": ["Filtered"], "moreDisabled": False}
    assert cases["append"] == {"cards": 3, "moreHidden": True}
    # A failed page keeps the cards and the More button to retry.
    assert cases["append_error"] == {"cards": 2, "moreHidden": False}
    assert cases["result_before_init"]["cards"] == 1
