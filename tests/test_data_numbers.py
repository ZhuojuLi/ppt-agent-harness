"""Section labels can change; data at the start of a sentence must remain accounted for."""
import sys
from pathlib import Path
from typing import Any

import pytest
from pptx import Presentation
from pptx.util import Inches

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

from ppt_agent.content_map import _number_text, compare_mapped, data_numbers, inventory
from ppt_agent.presentation import inspect_deck


@pytest.mark.parametrize(("text", "numbers"), [
    ("4.8亿元收入", ["4.8"]),
    ("15.5%增长率", ["15.5%"]),
    ("80 万元投入", ["80"]),
    ("26 年度营收", ["26"]),
    ("2026 年营收80亿元", ["2026", "80"]),
    ("15 %的复合增速", ["15"]),
    ("12 kg原料", ["12"]),
    ("80", ["80"]),
    ("４．８亿元收入", ["4.8"]),
    ("１５．５％增长率", ["15.5%"]),
    ("８０ 万元投入", ["80"]),
    ("4,800 万元投入", ["4,800"]),
    ("15:30开始", ["15", "30"]),
    ("15：30开始", ["15", "30"]),
    ("01  客群与消费场景", []),
    ("3. 渠道下沉，增长15%", ["15%"]),
    ("3.渠道下沉，增长15%", ["15%"]),
    ("3、渠道下沉，增长15%", ["15%"]),
    ("3 渠道下沉，增长15%", ["15%"]),
])
def test_data_numbers_distinguish_values_from_section_labels(text, numbers) -> None:
    assert data_numbers(text) == numbers


def _deck(path, text) -> Any:
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    slide.shapes.add_textbox(Inches(1), Inches(1), Inches(8), Inches(1)).text_frame.text = text
    deck.save(path)
    return path


@pytest.mark.parametrize(("source", "replacement", "missing"), [
    ("4.8亿元收入", "8亿元收入", ["4.8"]),
    ("15.5%增长率", "5%增长率", ["15.5%"]),
    ("80 万元投入", "万元投入", ["80"]),
    ("26 年度营收", "年度营收", ["26"]),
])
def test_rewrite_reports_missing_leading_data(tmp_path, source, replacement, missing) -> None:
    original = _deck(tmp_path / "original.pptx", source)
    edited = _deck(tmp_path / "edited.pptx", replacement)
    atom = inventory(inspect_deck(original))["atoms"][0]
    mapping = {"page_map": {"1": [1]}, "changes": {
        atom["id"]: {"action": "rewrite", "replacement": replacement, "reason": "缩短句子"},
    }}
    result = compare_mapped(original, edited, "rewrite", 1, mapping)
    issues = [i for i in result["issues"] if i["code"] == "rewrite_missing_numbers"]
    assert len(issues) == 1 and issues[0]["numbers"] == missing


def test_number_normalisation_preserves_existing_equivalences() -> None:
    assert _number_text("4,800万") == _number_text("4800万")
    assert _number_text("４，８００万") == _number_text("4800万")
    assert _number_text("１５％") == "15%"
