"""Opt-in freedom for the first new cover, without changing the shared theme or body pages."""
from __future__ import annotations

import os
import secrets
import copy
from pathlib import Path

import yaml


GUIDANCE = (
    "Cover design override (page 1 of a NEW deck only — treat Page 1 as a STANDALONE HERO POSTER crafted and "
    "visually audited FIRST before signing off the deck!): "
    "1) BUILT-IN COVER CRAFT CLI (`python3 -m ppt_agent.cover_craft`): "
    "   - WHITE-BACKDROP PRODUCT CUTOUT: whenever a fetched product/hardware photo has a bright-white studio "
    "background and goes onto a dark slide, NEVER paste a harsh white sticker rectangle onto dark charcoal! Run "
    "`python3 -m ppt_agent.cover_craft cutout deck/media/in.jpg deck/media/out-cutout.png` to strip the white backdrop "
    "to a crisp feathered transparent PNG so the product floats cleanly like an Apple/DJI keynote. "
    "   - LINEAR/STRIPE STUDIO AMBIENT GLOW: for non-photo executive/tech/training covers (or behind a floating "
    "product cutout), run `python3 -m ppt_agent.cover_craft glow deck/media/cover-glow.png --bg '#...' --glow1 '#...' "
    "--glow2 '#...' --pos right|center|top [--grid]` to render a silky ambient spotlight backdrop PNG, then place "
    "100% NATIVE EDITABLE title text on top! (Skip glow for Academic Defense — keep scholarly covers classic matte paper.) "
    "2) SUBJECT/PRODUCT NAME DOMINANCE (3-second test): the CORE PRODUCT/BRAND/TOPIC NAME itself MUST be the huge "
    "primary headline (48-64pt Bold) — NEVER shrink a named product like RoboCore or DJI Power 1000 into an 11pt kicker! "
    "3) ULTRA-MINIMAL ELEMENT BUDGET (2-4 crisp text blocks, 15-50 chars, 40-60% calm whitespace): bold Main Title + "
    "AT MOST ONE concise subtitle (<=16 chars, zero repetition) + optional short kicker/date. ZERO footnote/source/URL "
    "disclaimers, ZERO draft tags, ZERO event hours/venues, ZERO body KPIs or TOC preview on page 1. "
    "4) GENRE-MATCHED COMPOSITION & ZERO SPLIT LINES: Academic Defense -> Centered Classic Scholarly Serif paper "
    "(no flashy glow/color slabs); Executive Reports -> Centered Luminous Monolith over `cover_craft glow` (NEVER "
    "slice an empty right half off with a full-height vertical bar/line or cryptic 'H1'/'2026' watermark!); Photo Heroes "
    "-> transparent cutout on ambient glow OR full-bleed wide multi-stop gradient fade (zero face crop, zero text overlap). "
    "5) DEDICATED COVER-FIRST AUDIT: after render_pptd, inspect `page-0001.png` independently FIRST against all 5 gates "
    "(dominance, zero white sticker/harsh seam, studio depth & zero orphan vertical bar, zero small-print clutter, color harmony). "
    "The shared-header/type-scale/palette instructions govern non-cover pages: the cover may use its own page-local "
    "visual system while staying cohesive with the deck's tone. "
    "Design directly with write_file (choose_cover_direction is optional). Read ppt-maker references/cover.md."
)


def enabled(state=None) -> bool:
    state = state or {}
    return (os.getenv("PPT_COVER_DESIGN", "template").strip().lower() == "free"
            and not state.get("editing")
            and not any(str(p).lower().endswith(".pptx") for p in state.get("inputs", [])))


def is_free_cover(page) -> bool:
    return isinstance(page, dict) and page.get("pageType") == "cover" and page.get("coverDesign") == "free"


def choose_direction(state: dict, relative: str, directions: list[dict], selected: int | None = None) -> dict:
    """Persist the model's deliberate best-fit cover direction (no blind RNG forcing filler directions)."""
    if not enabled(state) or relative not in state.get("cover_design_files", []):
        raise ValueError("Direction exploration is only for the first free cover of a newly initialized deck.")
    choices = state.setdefault("cover_design_choices", {})
    if relative not in choices:
        if selected is None:
            pick = 1
        else:
            pick = int(selected)
            if not (1 <= pick <= len(directions)):
                raise ValueError(f"selected must be between 1 and {len(directions)}")
        choices[relative] = {"file": relative, "directions": copy.deepcopy(directions), "selected": pick,
                             "direction": copy.deepcopy(directions[pick - 1])}
    return {**copy.deepcopy(choices[relative]),
            "next": "Realise your chosen direction cleanly on the cover (keep page 1 focused on title + atmosphere, no body data/TOC clutter, smooth gradient blend for photos). Read references/pptd.md for element syntax."}


def prepare_cover(root: Path, result: dict) -> None:
    """Called after successful creation, never for edits. Touches only the first cover file and its feedback."""
    manifest = yaml.safe_load((root / "deck.pptd").read_text(encoding="utf-8"))
    if not result.get("pages") or result["pages"][0].get("type") != "cover":
        return
    relative = manifest["pages"][0]
    file = root / relative
    old = yaml.safe_load(file.read_text(encoding="utf-8"))
    title = next((e.get("content", {}).get("text", "") for e in old.get("elements", [])
                  if e.get("elementId") == "title"), manifest.get("title", ""))
    page = {"pageType": "cover", "coverDesign": "free", "headerless": True,
            "title": title, "elements": []}
    if result.get("style"):
        page["layout"] = "free"
    file.write_text(yaml.safe_dump(page, allow_unicode=True, sort_keys=False, width=1000), encoding="utf-8")
    first = result["pages"][0]
    first["slots"] = {"title": f"{title} — add this as editable title text when designing the whole cover with write_file"}
    if "layout" in first:
        first["layout"] = "free"
    first["budget"] = "Unhurried minimal title page ONLY: max 3-4 text elements (20-60 chars total) — optional short kicker + bold main title + ONE concise subtitle (no redundant 2nd sentence!) + optional 1-line date/org + ONE pure visual focal point. NO event hours/venues/city lists/sample counts/KPIs/TOC clutter on page 1!"
    result["cover_design"] = {"mode": "free", "file": first["file"], "title": title, "guidance": GUIDANCE,
        "exploration": {"optional": True, "tool": "choose_cover_direction",
            "instruction": "Design the strongest, cleanest cover directly with write_file (or optionally record 1-3 candidates with choose_cover_direction and pass selected=<best index>). Keep generous whitespace, never spoil body data/TOC on page 1, and blend hero subject photos smoothly with a wide gradient scrim."},
        "scope": "Use page-local colours and explicit text styles for the cover while staying cohesive with the deck. Keep deck.pptd and all other pages as planned; never change the shared theme to style just the cover.",
        "write": "Rewrite this first .page with native editable elements; keep pageType: cover and coverDesign: free. Render and inspect the actual page. A full-slide raster image is not an editable cover."}
    result["next"] = "For the first cover, follow cover_design above. For all other pages: " + result.get("next", "")
    if result.get("typography"):
        result["typography"] = "Non-cover pages only: " + result["typography"]
