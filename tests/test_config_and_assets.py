"""Tests for config.example.yaml loading, compact offline FontAwesome subset, and asset verifier CLI."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import yaml

from ppt_agent.config import Config
from ppt_agent.pptd_backend.pptd import ICON_ALIASES, ICON_FA_BUNDLE, icon_offline_available
from ppt_agent.pptd_backend.render import _icon_definition

ROOT = Path(__file__).resolve().parents[1]


def test_config_example_yaml_loads_and_validates() -> None:
    cfg_path = ROOT / "config.example.yaml"
    assert cfg_path.is_file()
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert raw["schema_version"] == 1
    for section in ("agent_runtime", "transport_limits", "slide_layout", "quality_gates", "outer_harness", "rsi_optimizer"):
        assert isinstance(raw.get(section), dict) and raw[section]
    cfg = Config.from_yaml(cfg_path)
    assert cfg.base_url == "https://api.openai.com/v1"
    assert cfg.model == "gpt-4.1"
    assert cfg.context_chars >= 16000


def test_compact_fontawesome_bundle_size_and_icon_resolution() -> None:
    assert ICON_FA_BUNDLE.is_file()
    size_bytes = ICON_FA_BUNDLE.stat().st_size
    assert size_bytes < 150 * 1024, f"Expected compact <150KB bundle, got {size_bytes} bytes"
    for alias, target in ICON_ALIASES.items():
        assert icon_offline_available(alias) is True
        assert icon_offline_available(target) is True
        w, h, path_d = _icon_definition(alias)
        assert w > 0 and h > 0 and path_d.startswith("M")
    assert icon_offline_available("nonexistent-icon-xyz") is False


def test_fetch_fontawesome_check_existing_cli() -> None:
    script = ROOT / "scripts" / "fetch_fontawesome.py"
    spec = importlib.util.spec_from_file_location("fetch_fontawesome", script)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.main(["--check-existing"]) == 0
