"""Tool friction seen in opt50 live logs: mis-copied paths, stringified arguments, one-page-at-a-time review refusals."""
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

from ppt_agent.storage import digest
from ppt_agent.tools import ToolRuntime

HASH = "da77fa683dc7a16dca95ff4754ca09bf72b62c1600ff5341b911a8cd96761bd3"


def _runtime(tmp_path) -> Any:
    workspace = tmp_path / "6b7ce631d415913069e77199a148343b" / "agent"
    pages = workspace / "renders" / HASH
    pages.mkdir(parents=True)
    for n, colour in ((1, "red"), (2, "green"), (3, "blue")):
        Image.new("RGB", (16, 9), colour).save(pages / f"page-{n:04d}.png")
    state = {"seen_images": {}, "queued_images": [], "renders": {}, "reviews": {}}
    runtime = ToolRuntime(workspace, SimpleNamespace(api_key=None, vision=True), state, None, None)
    return runtime, workspace, state


def test_mis_copied_render_hash_and_page_name_resolve_to_the_unique_render(tmp_path) -> None:
    runtime, workspace, _ = _runtime(tmp_path)
    for garbled in (HASH[:20] + HASH[21:], HASH + "a", HASH[:40]):
        result = runtime.execute("view_image", {"path": f"renders/{garbled}/page-0002.png"})
        assert result["ok"], result
        assert result["path"] == str(workspace / "renders" / HASH / "page-0002.png")
        assert result["path_corrected"]
    assert runtime.execute("view_image", {"path": f"renders/{HASH}/page-002.png"})["ok"]


def test_garbled_workspace_id_before_agent_prefix_resolves_inside_workspace(tmp_path) -> None:
    runtime, workspace, _ = _runtime(tmp_path)
    garbled = workspace.parent.parent / "6b7ce631d4159130699e77199a148343b" / "agent" / "renders" / HASH / "page-0001.png"
    result = runtime.execute("view_image", {"path": str(garbled)})
    assert result["ok"] and result["path"].startswith(str(workspace))


def test_ambiguous_or_outside_paths_are_not_guessed(tmp_path) -> None:
    runtime, workspace, _ = _runtime(tmp_path)
    other = workspace / "renders" / (HASH[:8] + "0" * 56)
    other.mkdir()
    shutil.copy(workspace / "renders" / HASH / "page-0001.png", other / "page-0001.png")
    result = runtime.execute("view_image", {"path": f"renders/{HASH[:30]}/page-0001.png"})
    assert not result["ok"]
    (workspace.parent / "deck.pptx").write_bytes(b"x")
    result = runtime.execute("deliver", {"pptx": str(workspace.parent / "deck.pptx"), "sources": ["deck"], "summary": "s",
                                         "limitations": []})
    assert not result["ok"] and "next to the workspace" in result["error"] and "renders/pptd/deck.pptx" in result["error"]
    # Writes are never redirected.
    assert not runtime.execute("write_file", {"path": str(workspace.parent / "x.txt"), "content": "x"})["ok"]


def test_deliver_missing_file_names_the_latest_render(tmp_path) -> None:
    runtime, workspace, _ = _runtime(tmp_path)
    (workspace / "renders" / "pptd").mkdir()
    (workspace / "renders" / "pptd" / "deck.pptx").write_bytes(b"x")
    result = runtime.execute("deliver", {"pptx": "华东汇报.pptx", "sources": ["deck"], "summary": "s", "limitations": []})
    assert not result["ok"] and "renders/pptd/deck.pptx" in result["error"]


def _register(runtime, workspace, state) -> Any:
    pages = [{"page": n, "path": str(workspace / "renders" / HASH / f"page-{n:04d}.png"),
              "sha256": digest(workspace / "renders" / HASH / f"page-{n:04d}.png")} for n in (1, 2, 3)]
    pptx = workspace / "deck.pptx"
    pptx.write_bytes(b"deck")
    state["renders"][digest(pptx)] = {"sha256": digest(pptx), "pages": pages}
    return pages


def test_record_review_lists_every_unseen_page_and_accepts_identical_bytes_seen_before(tmp_path) -> None:
    runtime, workspace, state = _runtime(tmp_path)
    pages = _register(runtime, workspace, state)
    args = {"pptx": "deck.pptx", "pages": [1, 2, 3], "verdict": "pass", "findings": "ok"}
    result = runtime.execute("record_review", args)
    assert not result["ok"] and "[1, 2, 3]" in result["error"] and pages[2]["path"] in result["error"]
    # Page 1 seen under this path; page 2's identical bytes were seen from an older render directory.
    state["seen_images"][pages[0]["path"]] = pages[0]["sha256"]
    state["seen_images"]["/old/render/page-0002.png"] = pages[1]["sha256"]
    result = runtime.execute("record_review", args)
    assert not result["ok"] and "[3]" in result["error"]
    state["seen_images"][pages[2]["path"]] = pages[2]["sha256"]
    assert runtime.execute("record_review", args)["ok"]


def test_stringified_array_argument_is_parsed_and_invalid_json_is_located(tmp_path) -> None:
    runtime, workspace, state = _runtime(tmp_path)
    pages = _register(runtime, workspace, state)
    for page in pages:
        state["seen_images"][page["path"]] = page["sha256"]
    ok = runtime.execute("record_review", {"pptx": "deck.pptx", "pages": "[1, 2, 3]", "verdict": "pass", "findings": "ok"})
    assert ok["ok"] and ok["pages"] == [1, 2, 3]
    bad = runtime.execute("record_review", {"pptx": "deck.pptx", "pages": '[1, 2}, 3]', "verdict": "pass", "findings": "x"})
    assert not bad["ok"] and "not valid JSON" in bad["error"] and "character" in bad["error"]


def test_schema_errors_are_short(tmp_path) -> None:
    runtime, _, _ = _runtime(tmp_path)
    result = runtime.execute("view_image", {"path": ["x" * 5000]})
    assert not result["ok"] and "expected string" in result["error"] and len(result["error"]) < 400


def test_non_mapping_page_write_reports_what_arrived(tmp_path) -> None:
    runtime, workspace, _ = _runtime(tmp_path)
    result = runtime.execute("write_file", {"path": "deck/pages/07-free.page", "content": "- just a list item\n- another"})
    assert not result["ok"] and "received 28 characters that parse as list" in result["error"]
    assert "'- just a list item" in result["error"]


def test_early_closed_json_string_updates_are_repaired_only_when_unambiguous() -> None:
    # Shapes copied from opt51 live errors (n2-emb t10, n1-emb t12, n2-c8 t6); last two must stay errors.
    cases = {
        '[{"elementId": "bar-label-1", "content": {"text": "x"}}, {"bounds": [160, 224, 152, 12]}, "elementId": '
        '"bar-value-1"}, {"content": {"text": "约7600亿"}, "elementId": "v"}]':
            [{"elementId": "bar-label-1", "content": {"text": "x"}},
             {"bounds": [160, 224, 152, 12], "elementId": "bar-value-1"},
             {"content": {"text": "约7600亿"}, "elementId": "v"}],
        '[{"elementId": "lead", "content": {"text": "适用：资金投入"}], "style": {}}, {"elementId": "tag", '
        '"content": {"text": "y"}}]':
            [{"elementId": "lead", "content": {"text": "适用：资金投入"}, "style": {}},
             {"elementId": "tag", "content": {"text": "y"}}],
        '[{"elementId": "metric-label", "content": {"text": "Q3到岗达成率"}], "bounds": [64, 152, 280, 24]}]':
            [{"elementId": "metric-label", "content": {"text": "Q3到岗达成率"}, "bounds": [64, 152, 280, 24]}],
        '[{"content": {"text": "09 · 核心判断", "elementId": "kicker"}, {"content": {"text": "b"}, "elementId": "k"}]': None,
        '[{"elementId": "owner-1", "content": {"text": "招聘组·王"(待分组)"}}]': None,
    }
    for text, expected in cases.items():
        assert ToolRuntime._repair_early_close(text, "array") == expected, text


def test_repaired_updates_are_applied_and_flagged(tmp_path) -> None:
    runtime, workspace, _ = _runtime(tmp_path)
    page = workspace / "deck" / "pages" / "01.page"
    page.parent.mkdir(parents=True)
    page.write_text("pageType: content\nelements:\n- {elementId: t, elementType: text, bounds: [0, 0, 100, 20], "
                    "content: {text: old}}\n", encoding="utf-8")
    result = runtime.execute("patch_pptd", {"path": "deck/pages/01.page",
                                            "updates": '[{"elementId": "t", "content": {"text": "new"}], "bounds": [0, 0, 120, 20]}]'})
    assert result["ok"], result
    assert result["arguments_repaired"] and "new" in page.read_text(encoding="utf-8")
