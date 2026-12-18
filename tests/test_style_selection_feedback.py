"""A new deck with palette but no style must not be described as an edit."""
import pytest
from test_style_packs import _runtime


@pytest.mark.parametrize("options", [
    {"palette": {"main": "#336633", "accent": "#BB7733"}},
    {"theme": "light"},
    {"pages": [{"type": "cover", "layout": "free", "title": "品牌介绍"}]},
])
def test_missing_style_tells_creation_how_to_recover(monkeypatch, tmp_path, options) -> None:
    monkeypatch.setenv("PPT_STYLE_PACKS", "brand-creative")
    runtime, _ = _runtime(tmp_path)
    result = runtime.execute("init_deck", {"path": "deck", "title": "品牌介绍",
        "pages": [{"type": "cover", "title": "品牌介绍"}], **options})
    assert not result["ok"]
    assert "require style" in result["error"]
    assert "palette" in result["error"] and "read_skill" in result["error"]
    assert "edits keep" not in result["error"]
    assert not (tmp_path / "deck").exists()
