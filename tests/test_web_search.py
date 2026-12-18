"""web_search tool: request shape, compact results, image download, errors, budget and key redaction.
A local HTTP server stands in for the baidu-search route and the image host (no network)."""
import io
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

from ppt_agent import tools as tools_module
from ppt_agent import web_search as websearch
from ppt_agent.agent import CREATION_SYSTEM, SYSTEM, active_tools
from ppt_agent.tools import ToolRuntime

KEY = "sk-test-search-key-123"
PAGE = """<html><head><title>Motus 官网</title><meta name="description" content="通用具身 Agent 平台">
<style>.x{color:red}</style><script>var junk = "SCRIPT_TEXT";</script></head>
<body><nav><a href="/drivers">Drivers</a><a href="https://github.com/x/y">GitHub</a> 导航文字</nav>
<h1>Give Embodied AI a Real Soul</h1><p>基于 ROS2，接入世界模型、LLM 与 VLM。</p>
<ul><li>十余家本体厂商</li><li>超60万行代码</li></ul>
<img src="/img/ok.png" alt="控制台截图"><img src="icon.svg"><a href="#top">top</a>
<footer>2026 页脚</footer></body></html>"""


def _png(size=(320, 200)) -> Any:
    buffer = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(buffer, "PNG")
    return buffer.getvalue()


class Handler(BaseHTTPRequestHandler):
    requests = []
    status = 200

    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:
        ctype, body = "image/png", b"not an image"
        if self.path == "/img/ok.png":
            body = _png()
        elif self.path == "/page":
            ctype, body = "text/html; charset=gbk", PAGE.encode("gbk")
        elif self.path == "/doc.pdf":
            ctype, body = "application/pdf", b"%PDF-1.4 ..."
        elif self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "http://10.0.0.1/secret")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Handler.requests.append({"auth": self.headers.get("Authorization"), "payload": payload, "path": self.path})
        if Handler.status != 200:
            self.send_response(Handler.status)
            self.end_headers()
            self.wfile.write(json.dumps({"error": {"message": "search_parameters.search_type bad"}}).encode())
            return
        host = f"http://127.0.0.1:{self.server.server_port}"
        kind = payload["search_parameters"]["search_type"]
        if payload["search_parameters"].get("time_range") == "week":
            results = []
        elif kind == "image":
            results = [{"id": "1", "title": "<p>故宫 太和殿</p>", "url": "http://x/1", "type": "image",
                        "image": {"url": host + "/img/ok.png", "width": "320", "height": "200"}},
                       {"id": "2", "title": "broken", "url": "http://x/2", "type": "image",
                        "image": {"url": host + "/img/bad.png", "width": "1", "height": "1"}}]
        else:
            results = [{"id": str(i), "title": f"标题{i}", "url": f"https://e.com/{i}", "website": "百度百科",
                        "date": "2026-10-26 13:16:45", "content": "正文" * 400, "type": "web", "rerank_score": 1.0}
                       for i in range(1, 8)]
        body = {"choices": [{"message": {"content": json.dumps({"query": "q", "results": results}, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 100, "total_tokens": 103}}
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body, ensure_ascii=False).encode())


@pytest.fixture
def server(monkeypatch) -> Any:
    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    Handler.requests, Handler.status = [], 200
    monkeypatch.setenv("PPT_SEARCH_API_KEY", KEY)
    monkeypatch.setenv("PPT_SEARCH_BASE_URL", f"http://127.0.0.1:{httpd.server_port}")   # /v1 appended
    monkeypatch.setattr(websearch, "ALLOW_PRIVATE_HOSTS", True)
    yield httpd
    httpd.shutdown()


def _runtime(tmp_path, state=None) -> Any:
    return ToolRuntime(tmp_path, SimpleNamespace(api_key=None, vision=True), state if state is not None else {}, None, None)


def test_tool_is_available_in_both_chains_and_prompted() -> None:
    assert "web_search" in {s["function"]["name"] for s in active_tools({})}
    assert "web_search" in {s["function"]["name"] for s in active_tools({"editing": {"policy": "expand"}})}
    assert "web_search" in CREATION_SYSTEM and "web_search" in SYSTEM


def test_web_search_compacts_results_and_saves_full_log(tmp_path, server) -> None:
    result = _runtime(tmp_path).execute("web_search", {"query": "新能源汽车 2026 销量", "top_k": 3, "time_range": "month"})
    assert result["ok"], result
    sent = Handler.requests[0]
    assert sent["path"] == "/v1/chat/completions" and sent["auth"] == f"Bearer {KEY}"
    assert sent["payload"]["model"] == "baidu-search"
    assert sent["payload"]["search_parameters"] == {"search_type": "web", "top_k": 3, "time_range": "month"}
    assert result["count"] == 3
    first = result["results"][0]
    assert first == {"title": "标题1", "url": "https://e.com/1", "site": "百度百科", "date": "2026-10-26",
                     "snippet": first["snippet"]}
    assert len(first["snippet"]) <= 501
    saved = json.loads((tmp_path / result["full_results"]).read_text())
    assert len(saved["results"]) == 7 and saved["results"][0]["content"] == "正文" * 400
    assert KEY not in json.dumps(result)


def test_image_search_downloads_verified_images_only(tmp_path, server) -> None:
    result = _runtime(tmp_path).execute("web_search", {"query": "太和殿", "search_type": "image",
                                                       "download": True, "save_dir": "deck/media"})
    assert result["ok"], result
    good, bad = result["results"]
    assert good["page_title"] == "故宫 太和殿" and "title" not in good   # hosting page, not the picture
    assert good["saved"].startswith("deck/media/") and (tmp_path / good["saved"]).is_file()
    assert good["size"] == "320x200"
    assert "saved" not in bad and "not a readable image" in bad["download_error"]
    assert "1 image(s) saved" in result["next"]


def test_saved_images_come_back_as_an_attached_contact_sheet(tmp_path, server) -> None:
    # A model run downloaded 9 on-topic photos, never opened them, and dropped every picture
    # because the hosting pages' titles were unrelated news headlines. The tool now shows the pictures.
    runtime = _runtime(tmp_path)
    result = runtime.execute("web_search", {"query": "太和殿", "search_type": "image",
                                             "download": True, "save_dir": "deck/media"})
    sheet = tmp_path / result["contact_sheet"]
    assert sheet.is_file() and not sheet.is_relative_to(tmp_path / "deck")      # never mistaken for a candidate
    assert [a["path"] for a in runtime.state["queued_images"]] == [str(sheet)]
    assert "contact sheet" in result["next"] and "page_title" in result["next"]
    assert result["contact_sheet_labels"] == {"1": result["results"][0]["saved"]}
    assert runtime.state["saved_images"] == [result["results"][0]["saved"]]     # init_deck checks these get a page


def test_no_contact_sheet_without_saved_images_or_vision(tmp_path, server) -> None:
    runtime = _runtime(tmp_path)
    result = runtime.execute("web_search", {"query": "太和殿", "search_type": "image"})
    assert "contact_sheet" not in result and not runtime.state.get("queued_images")
    blind = ToolRuntime(tmp_path / "b", SimpleNamespace(api_key=None, vision=False), {}, None, None)
    result = blind.execute("web_search", {"query": "太和殿", "search_type": "image", "download": True, "save_dir": "deck/media"})
    assert result["ok"] and "contact_sheet" not in result and not blind.state.get("queued_images")


def test_download_rules(tmp_path, server) -> None:
    runtime = _runtime(tmp_path)
    assert "image" in runtime.execute("web_search", {"query": "x", "download": True})["error"]
    (tmp_path / "inputs").mkdir()
    assert not runtime.execute("web_search", {"query": "x", "search_type": "image", "download": True,
                                              "save_dir": "inputs"})["ok"]
    assert not runtime.execute("web_search", {"query": "x", "search_type": "video"})["ok"]   # schema enum
    assert Handler.requests == []


def test_http_error_is_reported_without_crash(tmp_path, server) -> None:
    Handler.status = 422
    result = _runtime(tmp_path).execute("web_search", {"query": "x"})
    assert not result["ok"] and "HTTP 422" in result["error"] and "search_type bad" in result["error"]


def test_not_configured_and_unreachable(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("PPT_SEARCH_API_KEY", raising=False)
    monkeypatch.delenv("SEARCH_API_KEY", raising=False)
    result = _runtime(tmp_path).execute("web_search", {"query": "x"})
    assert not result["ok"] and "not configured" in result["error"]
    monkeypatch.setenv("PPT_SEARCH_API_KEY", KEY)
    monkeypatch.setenv("PPT_SEARCH_BASE_URL", "http://127.0.0.1:9/v1")
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    result = _runtime(tmp_path).execute("web_search", {"query": "x"})
    assert not result["ok"] and "unreachable" in result["error"]


def test_budget_caps_searches(tmp_path, server, monkeypatch) -> None:
    monkeypatch.setattr(tools_module, "MAX_WEB_SEARCHES", 2)
    state = {}
    runtime = _runtime(tmp_path, state)
    assert runtime.execute("web_search", {"query": "a"})["searches_left"] == 1
    assert runtime.execute("web_search", {"query": "b"})["ok"]
    capped = runtime.execute("web_search", {"query": "c"})
    assert not capped["ok"] and "budget" in capped["error"] and len(Handler.requests) == 2
    assert state["web_search_calls"] == 2


def test_search_key_is_redacted_from_any_tool_result(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("PPT_SEARCH_API_KEY", KEY)
    (tmp_path / "leak.txt").write_text(f"token={KEY}\n")
    result = _runtime(tmp_path).execute("read_file", {"path": "leak.txt"})
    assert KEY not in json.dumps(result) and "[REDACTED]" in json.dumps(result)


def test_empty_time_filtered_search_retries_unfiltered(tmp_path, server) -> None:
    result = _runtime(tmp_path).execute("web_search", {"query": "x", "time_range": "week"})
    assert result["ok"] and result["count"] == 5 and "unfiltered" in result["time_range_note"]
    assert [r["payload"]["search_parameters"].get("time_range") for r in Handler.requests] == ["week", None]
    assert result["searches_left"] == 23        # one tool call = one budget unit


def test_titles_drop_truncated_tag_fragments() -> None:
    from ppt_agent.web_search import _clean
    assert _clean("p>月神闪蝶幻影亚种, i>morpho cisseis /i> (hewitson") == "月神闪蝶幻影亚种, morpho cisseis (hewitson"
    assert _clean("<p>太和殿,又称\"<a target=\"") == "太和殿,又称\""


def test_fetch_url_extracts_text_links_images_and_saves(tmp_path, server) -> None:
    base = f"http://127.0.0.1:{server.server_port}"
    result = _runtime(tmp_path).execute("fetch_url", {"url": base + "/page"})
    assert result["ok"], result
    assert result["title"] == "Motus 官网" and result["description"] == "通用具身 Agent 平台"
    text = result["text"]
    assert "# Give Embodied AI a Real Soul" in text and "- 十余家本体厂商" in text and "超60万行代码" in text
    assert "SCRIPT_TEXT" not in text and "color:red" not in text and "导航文字" not in text and "页脚" not in text
    assert {"url": base + "/drivers", "text": "Drivers"} in result["links"]
    assert result["links"][0]["url"].startswith(base)            # same-site links first
    assert result["images"] == [{"url": base + "/img/ok.png", "alt": "控制台截图"}]
    assert (tmp_path / result["saved_text"]).read_text().startswith("# Motus 官网")
    image = _runtime(tmp_path).execute("fetch_url", {"url": base + "/img/ok.png", "save_dir": "deck/media"})
    assert image["ok"] and image["saved"].startswith("deck/media/") and image["size"] == "320x200"


def test_fetch_url_truncates_and_rejects(tmp_path, server, monkeypatch) -> None:
    base = f"http://127.0.0.1:{server.server_port}"
    runtime = _runtime(tmp_path)
    assert "PDF" in runtime.execute("fetch_url", {"url": base + "/doc.pdf"})["error"]
    assert not runtime.execute("fetch_url", {"url": "file:///etc/passwd"})["ok"]           # schema pattern
    monkeypatch.setattr(websearch, "ALLOW_PRIVATE_HOSTS", False)
    assert "private" in runtime.execute("fetch_url", {"url": base + "/page"})["error"]
    assert "private" in runtime.execute("fetch_url", {"url": "http://169.254.169.254/latest"})["error"]


def test_redirect_to_internal_address_is_blocked(tmp_path, server, monkeypatch) -> None:
    calls = []
    def check(url: str) -> None:
        calls.append(url)
        if "10.0.0.1" in url:
            raise websearch.SearchError("private/internal addresses cannot be fetched")
    monkeypatch.setattr(websearch, "_check_host", check)
    result = _runtime(tmp_path).execute("fetch_url", {"url": f"http://127.0.0.1:{server.server_port}/redirect"})
    assert not result["ok"] and "private" in result["error"] and calls[-1] == "http://10.0.0.1/secret"


def test_forum_results_are_marked_low_reliability() -> None:
    from ppt_agent.web_search import compact, reliability
    assert reliability("https://xueqiu.com/123/456").startswith("low")
    assert reliability("https://guba.eastmoney.com/news,1.html").startswith("low")
    assert reliability("https://www.nbd.com.cn/articles/1.html") is None
    assert compact({"title": "t", "url": "https://xueqiu.com/1/2", "content": "c"}, "web")["reliability"].startswith("low")
    assert "reliability" not in compact({"title": "t", "url": "https://docs.robocore.org", "content": "c"}, "web")


def test_fetch_tool_in_both_chains_and_prompt_rules() -> None:
    names = {s["function"]["name"] for s in active_tools({})}
    assert "fetch_url" in names
    for text in (CREATION_SYSTEM, SYSTEM):
        assert "official pages first with fetch_url" in text and "雪球" in text and "never turn a vague amount" in text
        assert "never guess domains" in text and "目标，非当前完成量" in text and "access date" in text
        assert "one topic per content page" not in text           # planning guidance only arrives with research


def test_page_images_rank_body_first_collapse_strips_and_find_embedded() -> None:
    import ppt_agent.web_search as ws
    from ppt_agent.web_search import fetch_page
    logos = "".join(f'<img src="/eco/l{i}.png" alt="L{i}">' for i in range(6))
    html = (f'<html><body><header><img src="/chrome/site.png"></header>{logos}<article><p>{"正文" * 200}</p>'
            '<img src="/news/photo.jpg" alt="现场"><img src="https://github.com/o/r/blob/main/docs/a.png"></article>'
            '<script>self.__next_f.push(["/images/dashboard.png"])</script><img src="/favicon-32.png"></body></html>')
    class H:
        def get_content_type(self) -> str: return "text/html"
        def get_content_charset(self) -> str: return "utf-8"
    ws_raw = ws._fetch_raw
    try:
        ws._fetch_raw = lambda url: (url, H(), html.encode())
        page = fetch_page("https://site.example/p")
    finally:
        ws._fetch_raw = ws_raw
    urls = [i["url"] for i in page["images"]]
    assert urls[:2] == ["https://site.example/news/photo.jpg", "https://github.com/o/r/raw/main/docs/a.png"]
    assert "https://site.example/images/dashboard.png" in urls
    assert not any("favicon" in u for u in urls)
    assert sum("/eco/" in u for u in urls) == 4 and page["images"][-1]["alt"].startswith("+3 more")
    assert page["text"].startswith("正文")                     # <article> body preferred


def test_snippets_report_mentioned_sites_and_guess_hint(monkeypatch) -> None:
    from ppt_agent.web_search import SearchError, _check_host, compact
    entry = compact({"title": "t", "url": "https://stock.10jqka.com.cn/x",
                     "content": "社区官网(docs.robocore.org)已开放，代码见 github.com/example-org/robocore。"}, "web")
    assert entry["mentioned_sites"] == ["docs.robocore.org", "github.com/example-org/robocore"]
    import socket
    def fail(*a, **k) -> None: raise socket.gaierror()
    monkeypatch.setattr(socket, "getaddrinfo", fail)
    with pytest.raises(SearchError, match="Do not guess domains"):
        _check_host("https://robocore.org")


def test_research_planning_guidance_arrives_once_and_not_in_edits(tmp_path, server) -> None:
    state = {}
    runtime = _runtime(tmp_path, state)
    first = runtime.execute("web_search", {"query": "a"})
    assert "one topic per content page" in first["deck_planning"] and "Card grids and bullet lists are not anchors" in first["deck_planning"]
    assert "deck_planning" not in runtime.execute("web_search", {"query": "b"})
    base = f"http://127.0.0.1:{server.server_port}"
    assert "deck_planning" not in runtime.execute("fetch_url", {"url": base + "/page"})
    edit = _runtime(tmp_path, {"editing": {"policy": "expand"}})
    assert "deck_planning" not in edit.execute("fetch_url", {"url": base + "/page"})


def test_create_md_carries_research_override_only_after_research(tmp_path, server) -> None:
    from ppt_agent.skills import SkillRegistry
    state = {"loaded_skills": []}
    runtime = ToolRuntime(tmp_path, SimpleNamespace(api_key=None), state, SkillRegistry(), None)
    plain = runtime.execute("read_skill", {"name": "ppt-maker", "resource": "references/create.md"})
    assert plain["ok"] and "research_deck_override" not in plain
    runtime.execute("web_search", {"query": "a"})
    after = runtime.execute("read_skill", {"name": "ppt-maker", "resource": "references/create.md"})
    assert "replace the page-count default" in after["research_deck_override"]
    edit = ToolRuntime(tmp_path, SimpleNamespace(api_key=None), {"loaded_skills": [], "editing": {"policy": "expand"},
                       "web_search_calls": 1}, SkillRegistry(), None)
    assert "research_deck_override" not in edit.execute("read_skill", {"name": "ppt-maker", "resource": "references/create.md"})


README_STATUS = """### Multi-Agent Peers
Status: partly implemented. Measured on two test rigs:
mDNS discovery, SAS pairing
works — both rigs paired
Tool proxy, outbound (calling a peer's tools)
not implemented — nothing registers a peer as a synthetic MCP entry
Messaging (lan ChannelAdapter)
code exists, not exercised — no lan channel was configured
Cloud roster discovery
stub"""


def test_status_hints_surface_readme_limits_and_repo_links() -> None:
    """gs-v2b bs01: the README status table was read and ignored; another run never saw the site's GitHub link."""
    hints = websearch.status_hints("https://github.com/org/proj", README_STATUS, [])
    lines = hints["implementation_status"]["lines"]
    assert "Tool proxy, outbound (calling a peer's tools) — not implemented — nothing registers a peer as a synthetic MCP entry" in lines
    assert "Messaging (lan ChannelAdapter) — code exists, not exercised — no lan channel was configured" in lines
    assert "Cloud roster discovery — stub" in lines and not any(l.startswith("mDNS") for l in lines)
    assert "repositories" not in hints
    site = websearch.status_hints("https://motus.example.com/zh", "平台介绍", [
        {"url": "https://motus.example.com/zh/drivers", "text": "驱动"},
        {"url": "https://github.com/org/proj", "text": ""}, {"url": "https://github.com/org/proj/tree/main/docs", "text": ""}])
    assert site == {"repositories": {"urls": ["https://github.com/org/proj"], "next": site["repositories"]["next"]}}


def test_fetch_url_status_hints_only_with_packs(tmp_path, monkeypatch) -> None:
    page = {"kind": "text", "url": "https://github.com/org/proj", "title": "proj", "description": "",
            "text": README_STATUS, "links": [], "images": []}
    monkeypatch.setattr(websearch, "fetch_page", lambda url: dict(page))
    monkeypatch.delenv("PPT_STYLE_PACKS", raising=False)
    assert "implementation_status" not in _runtime(tmp_path / "off").execute("fetch_url", {"url": page["url"]})
    monkeypatch.setenv("PPT_STYLE_PACKS", "business-stage")
    assert "implementation_status" in _runtime(tmp_path / "on").execute("fetch_url", {"url": page["url"]})


def test_unreachable_repository_explains_fallback_only_with_packs(tmp_path, monkeypatch) -> None:
    """gs-v2c: github.com timed out in every run; the model retried 2-5 times, then used marketing claims unlabelled."""
    def boom(url) -> None:
        raise websearch.SearchError(f"could not fetch {url} (TimeoutError: timed out)")
    monkeypatch.setattr(websearch, "fetch_page", boom)
    monkeypatch.delenv("PPT_STYLE_PACKS", raising=False)
    off = _runtime(tmp_path / "off").execute("fetch_url", {"url": "https://github.com/org/proj"})
    assert not off["ok"] and "官网介绍" not in off["error"]
    monkeypatch.setenv("PPT_STYLE_PACKS", "business-stage")
    on = _runtime(tmp_path / "on").execute("fetch_url", {"url": "https://github.com/org/proj"})
    assert not on["ok"] and "do not retry" in on["error"] and "官网介绍" in on["error"]
    other = _runtime(tmp_path / "x").execute("fetch_url", {"url": "https://news.example.com/a"})
    assert "官网介绍" not in other["error"]
