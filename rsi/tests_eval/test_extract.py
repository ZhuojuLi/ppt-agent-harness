import json

import pytest
from ppt_eval.common import digest
from ppt_eval.extract import read_deck
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE
from pptx.util import Inches


def test_chart_values_have_semantic_labels_but_are_not_native_chars(fixtures) -> None:
    path = fixtures["baseline"].with_suffix(".pptx")
    before = digest(path)
    deck = read_deck(path)
    assert deck["page_count"] == 3
    assert "销售额: 华东:4.21 华南:2.83" in deck["slides"][1]["text"]
    assert "订单数: 华东:421 华南:283" in deck["slides"][1]["text"]
    assert deck["slides"][1]["native_text_chars"] == 0
    assert deck["slides"][0]["native_text_chars"] > 0
    assert deck["stats"]["chart_count"] == 1
    assert deck["slides"][1]["charts"][0]["series"][0]["plot_type"]
    assert digest(path) == before
    json.dumps(deck, allow_nan=False)


def test_native_slide_order_notes_and_table(tmp_path) -> None:
    prs = Presentation()
    for i in range(12):
        s = prs.slides.add_slide(prs.slide_layouts[6])
        s.shapes.add_textbox(0, 0, Inches(2), Inches(1)).text = str(i + 1)
    s = prs.slides[0]
    s.notes_slide.notes_text_frame.text = "仅备注，不在正文"
    table = s.shapes.add_table(2, 2, Inches(1), Inches(2), Inches(4), Inches(2)).table
    table.cell(0, 0).text = "地区"
    table.cell(1, 0).text = "华东"
    table.cell(1, 1).text = "4.21"
    path = tmp_path / "ordered.pptx"
    prs.save(path)
    d = read_deck(path)
    assert [s["text"].splitlines()[0] for s in d["slides"]] == [str(i) for i in range(1, 13)]
    assert "仅备注" not in d["slides"][0]["text"]
    assert "仅备注" in d["slides"][0]["notes"]
    assert d["stats"]["table_count"] == 1
    assert d["slides"][0]["text"].count("华东") == 1
    assert d["slides"][0]["native_text_chars"] >= len("1地区华东4.21")


def test_nested_group_geometry_maps_to_emitted_shape_index(tmp_path) -> None:
    prs = Presentation()
    s = prs.slides.add_slide(prs.slide_layouts[6])
    group = s.shapes.add_group_shape()
    group.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(1), Inches(1), Inches(2), Inches(1)).text = "group text"
    s.shapes.add_textbox(Inches(20), Inches(1), Inches(2), Inches(1)).text = "outside"
    path = tmp_path / "group.pptx"
    prs.save(path)
    d = read_deck(path)["slides"][0]
    assert "group text" in d["text"]
    assert d["geometry_suspects"][0]["shape_index"] == 2
    assert d["shapes"][2]["text"] == "outside"


def test_invalid_pptx_raises(tmp_path) -> None:
    path = tmp_path / "invalid.pptx"
    path.write_text("not a package")
    with pytest.raises((OSError, ValueError, KeyError, Exception)):  # noqa: B017
        read_deck(path)
