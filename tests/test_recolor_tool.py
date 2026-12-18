"""Editing-only image operations must preserve source assets and workspace boundaries."""
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

from ppt_agent.agent import active_tools
from ppt_agent.tools import ToolRuntime


def _runtime(tmp_path, policy=None) -> Any:
    state = {"editing": {"policy": policy}} if policy else {}
    return ToolRuntime(tmp_path, SimpleNamespace(api_key=None), state, None, None)


def _arguments() -> dict[str, Any]:
    return {"path": "orange.png", "output": "media/blue.png",
            "source_color": "#FF8000", "target_color": "#0040FF"}


def test_recolor_tool_is_edit_only_and_requires_restyle(tmp_path) -> None:
    assert "recolor_image" not in {s["function"]["name"] for s in active_tools({})}
    assert "recolor_image" in {s["function"]["name"] for s in active_tools({"editing": {"policy": "restyle"}})}
    Image.new("RGB", (8, 8), "#FF8000").save(tmp_path / "orange.png")
    for policy in (None, "expand", "shrink", "rewrite"):
        result = _runtime(tmp_path, policy).execute("recolor_image", _arguments())
        assert not result["ok"] and "restyle" in result["error"]
    assert not (tmp_path / "media").exists()


def test_recolor_tool_writes_new_asset_without_changing_source_or_page(tmp_path) -> None:
    Image.new("RGB", (8, 8), "#FF8000").save(tmp_path / "orange.png")
    original = (tmp_path / "orange.png").read_bytes()
    page = tmp_path / "01.page"
    page.write_text("background: {type: image, src: orange.png}\n", encoding="utf-8")
    result = _runtime(tmp_path, "restyle").execute("recolor_image", _arguments())
    assert result["ok"], result
    assert (tmp_path / "orange.png").read_bytes() == original
    assert "src: orange.png" in page.read_text(encoding="utf-8")
    with Image.open(tmp_path / "media" / "blue.png") as image:
        assert image.format == "PNG" and image.size == (8, 8)
        assert image.getpixel((0, 0))[2] > image.getpixel((0, 0))[0]
    assert "background.src" in result["next"]


def test_recolor_tool_obeys_workspace_and_read_only_input_paths(tmp_path) -> None:
    Image.new("RGB", (8, 8), "#FF8000").save(tmp_path / "orange.png")
    runtime = _runtime(tmp_path, "restyle")
    for patch, expected in (({"output": "../escape.png"}, "inside"),
                            ({"path": "../outside.png"}, "inside"),
                            ({"output": "inputs/blue.png"}, "read-only")):
        result = runtime.execute("recolor_image", {**_arguments(), **patch})
        assert not result["ok"] and expected in result["error"]
    assert not (tmp_path / "media").exists()
