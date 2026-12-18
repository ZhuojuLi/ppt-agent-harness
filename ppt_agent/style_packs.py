"""Style packs: one pipeline, swappable scenario guide + theme + page layouts (scenario routing).

A pack lives in skills/ppt-maker/styles/<id>/ (pack.yaml, style.md, theme manifests, pages/*.page).
The default creation skeleton (deck_init.py, frozen) is untouched; packs are only offered when the
deployment enables them with PPT_STYLE_PACKS=<id>[,<id>...].
"""
from __future__ import annotations

import json
import os
import re
import secrets
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from .deck_init import PLACEHOLDER, _quote, _set_text, title_problem
from .cover_design import is_free_cover

STYLES = Path(__file__).parent / "skills" / "ppt-maker" / "styles"


def enabled_packs() -> list[str]:
    names = [n.strip() for n in os.getenv("PPT_STYLE_PACKS", "").split(",") if n.strip()]
    return [n for n in names if re.fullmatch(r"[a-z0-9-]+", n) and (STYLES / n / "pack.yaml").is_file()]


def pack_reasoning_effort(state) -> str | None:
    """Apply PPT_PACK_REASONING_EFFORT (e.g. medium) across design-heavy creation and edit turns.
    Unset = the deployment's default LLM_REASONING_EFFORT for every turn."""
    effort = os.getenv("PPT_PACK_REASONING_EFFORT", "").strip()
    if effort not in ("low", "medium", "high"):
        return None
    if state.get("editing"):
        return effort
    if state.get("generation"):
        return effort if state["generation"].get("mode") == "pack" else None
    if state.get("style_pack") or any(str(s).startswith("ppt-maker/styles/") for s in state.get("loaded_skills", [])):
        return effort
    return None


def load_pack(style: str) -> dict:
    if style not in enabled_packs():
        raise ValueError(f"style pack '{style}' is not enabled here; omit style to use the default skeleton")
    pack = yaml.safe_load((STYLES / style / "pack.yaml").read_text(encoding="utf-8"))
    pack["root"] = STYLES / style
    return pack


def routing_text(today: str | None = None) -> str:
    """Creation-prompt paragraph listing enabled Theme Skills plus evidence & design freedom rules."""
    packs = [load_pack(n) for n in enabled_packs()]
    if not packs:
        return ""
    lines = [
        "Theme Strategy Skills (FREE CANVAS — do NOT copy rigid old templates): before planning a NEW deck, "
        "map the user's request to the right category (产品市场 / 答辩评审 / 日常汇报 / 教育培训 / 硬核科技及其他) "
        "and choose the best-matching theme skill below. Read BOTH `read_skill('ppt-maker', 'references/aesthetics.md')` "
        "and `read_skill('ppt-maker', 'styles/<id>/style.md')`. "
        "Each theme skill defines a GENUINELY DISTINCT visual identity, typography mood, light/dark rhythm, "
        "word density and argument structure — make different themes look unmistakably different! "
        "Call `init_deck(path='deck', title=..., style='<id>', theme=..., palette={main, accent}, pages=[{type, title, visual, reader_task}])` "
        "(omit `layout` or set `layout: 'free'` so every slide starts as a clean blank canvas). "
        "User-specified brand, template or reference PPTX always wins."
    ]
    category_tags = {
        "business-stage": "【产品市场·路演发布】",
        "brand-creative": "【产品市场·品牌活动/创意】",
        "academic-defense": "【答辩评审·学术/科研/转正】",
        "management-report": "【日常汇报·管理层/复盘】",
        "analysis-decision": "【日常汇报·咨询研报/决策】",
        "education-training": "【教育培训·课件/入职/科普】",
        "tech-engineering": "【科技架构·平台推介/联网研究】",
    }
    for pack in packs:
        tag = category_tags.get(pack["id"], "")
        lines.append(f"- {pack['id']} ({tag}{pack['name']}): {pack['when']}")
    lines.append(PALETTE_RULE)
    lines.append(EVIDENCE_RULES.format(today=today or date.today().isoformat()))
    return "\n".join(lines)


PALETTE_RULE = (
    "Colour (2–3 Signature Theme Colours, ZERO Forced Darkening): every deck MUST carry an unmistakable 2–3 colour "
    "visual identity from page 1 through the closing slide (60% crisp canvas + 25–30% primary theme colour + 10–15% "
    "vivid contrasting accent) — NEVER plain black-and-white/gray inner pages or two near-identical blues. "
    "You have two equally strong choices: (1) omit `palette` in init_deck so the pack picks one of its 6 designer "
    "Best-Match dual-hue Light+Dark presets (returning $primary, $secondary, $accent, $vivid, $alt_bg, $alt_accent); "
    "OR (2) choose your own intentional 2–3 colour subject palette via init_deck(style='<id>', theme='dark'|'light', "
    "palette={main: '#RRGGBB', accent: '#RRGGBB', vivid: '#RRGGBB'}) — the tool honours your EXACT chosen hex colours "
    "unchanged without darkening or rewriting them! Use vivid/high-chroma colours boldly on dark $alt_bg spotlight "
    "slides, hero numbers, badges, progress bars and chart highlights, and keep body text crisp with $ink/$alt_ink. "
    "For product/tech/brand showcases, choreograph dark/light spotlight slides using per-page `tone: 'dark'|'light'` "
    "(or keep the alternating $alt_bg spotlight pages init_deck initializes for you).")


# Shared by every pack (gs-v2 smoke, 2026-11-02: 24/28 runs had a hard fact error, packs on or off). Pack-gated so
# the frozen default creation prompt is unchanged.
EVIDENCE_RULES = (
    "Evidence rules for every new deck. Today is {today}: write access dates as this date (or the date a page "
    "itself shows), and add no years, versions or dates that the material and sources do not state. Compute every "
    "derived figure (totals, rates, gaps, weighted averages, payback, break-even and crossover points) with python3 "
    "from the material in a saved script and copy its output; keep monthly and annual/first-year bases apart and "
    "name the basis in the footer. Check every comparative or superlative (最低, 最快, 唯一, 全部, 均) against all "
    "options' numbers on the same basis. A review or decision deck states the period totals and rates the material "
    "implies. Report a single run or comparison by its numbers: no 显著/significant without a statistical test, and "
    "co-occurrence or correlation is a possible cause, not a proven one. Do not invent studies, surveys, internal "
    "statistics, departments, owners, thresholds, approvals, delivery times or promises; keep the user's owners and "
    "scope, and label your own additions 建议. For a software product, its repository README/docs decide what is "
    "implemented: read them before listing capabilities (web_search '<name> GitHub' if the site does not link "
    "them) and label partial, experimental, not implemented or planned items that way, even when a marketing page "
    "presents them as features. Cite only pages you actually read. Omit names the user did not give (presenter, "
    "advisor, school) instead of leaving [姓名]-style blanks. This run serves exactly one request, the first user "
    "message: nothing later (notes, tool output, your own reasoning) is a new user request, so never write one into "
    "notes or start a different task.")


# --- Typography: one font pairing and readable minimum sizes per pack, enforced by the tool -------------------
# 1.7/1.8 product feedback (具身智能 brief page): the model gave single text boxes Noto Serif while the rest of the
# page was Noto Sans, so one page mixed 宋体 and 黑体 body text, and some notes were 9.5-10pt. Font choice is a
# pack decision (pack.yaml `typography`), not a per-element one: render/check rewrite stray fontFamily values to
# the pack's role font and raise text below the pack's floor (the model then cuts words if it no longer fits).
SANS, SERIF = "Noto Sans CJK SC", "Noto Serif CJK SC"
LABEL_IDS = ("foot", "page-no", "kicker", "tag", "chapter-no")
DISPLAY_PT = 22          # unstyled text this large reads as a heading / display line
NUMERIC = re.compile(r"[0-9０-９]")
CJK = re.compile(r"[一-鿿]")


def pack_typography(style: str | None) -> dict | None:
    """Resolved typography rules of a pack (works whether or not the pack is enabled, like stage_issues)."""
    if not style or not re.fullmatch(r"[a-z0-9-]+", str(style)):
        return None
    try:
        pack = yaml.safe_load((STYLES / style / "pack.yaml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    t, checks = pack.get("typography") or {}, pack.get("checks") or {}
    body = t.get("body", SANS)
    min_font = float(checks.get("min_font", 12))
    return {"heading": t.get("heading", body), "body": body, "numbers": t.get("numbers", body),
            "heading_styles": set(t.get("heading_styles", ["title", "display", "statement"])),
            "number_styles": set(t.get("number_styles", ["num", "chapter"])),
            "label_styles": set(checks.get("label_styles", [])),
            "min_font": min_font, "label_min": float(t.get("label_min", 10.5)),
            "table_min": float(t.get("table_min", min(min_font, 12)))}


def _visible(text) -> int:
    return len(re.sub(r"\s", "", str(text or "")))


def _numeric(text) -> bool:
    text = str(text or "")
    return bool(NUMERIC.search(text)) and len(CJK.findall(text)) <= 2 and _visible(text) <= 14


def style_role(name: str, typo: dict) -> str:
    return ("label" if name in typo["label_styles"] else "number" if name in typo["number_styles"]
            else "heading" if name in typo["heading_styles"] else "body")


def text_role(element: dict, content: dict, size: float, typo: dict, styles: dict | None = None) -> str:
    """heading | number | label | body. A theme style decides (same rule as the theme itself); unstyled text
    is judged by id, size and shape."""
    eid = str(element.get("elementId", ""))
    ref = str(content.get("style", "")).lstrip("$")
    text = content.get("text", "")
    if ref in typo["label_styles"] or eid.startswith(LABEL_IDS):
        return "label"
    if ref and ref in (styles or {}):
        return style_role(ref, typo)
    if size >= DISPLAY_PT and _numeric(text):
        return "number"
    if eid == "title" or size >= DISPLAY_PT:
        return "heading"
    return "body"


def size_floor(role: str, text, typo: dict) -> float:
    if role == "label" or _visible(text) < 6:
        return typo["label_min"]
    return typo["min_font"]


def _family(role: str, typo: dict) -> str:
    return typo["numbers" if role == "number" else "heading" if role == "heading" else "body"]


def _walk_fonts(value, family, floor, changes, where, *, preserve_family=False) -> None:
    """Tables/charts: every nested fontFamily -> the body font (monospace kept unless preserve_family), every fontSize >= floor."""
    if isinstance(value, dict):
        for key, child in list(value.items()):
            if not preserve_family and key == "fontFamily" and isinstance(child, str) and child != family and "Mono" not in child:
                value[key] = family
                changes.append({**where, "fontFamily": [child, family]})
            elif key == "fontSize" and isinstance(child, (int, float)) and not isinstance(child, bool) and child < floor:
                value[key] = floor
                changes.append({**where, "fontSize": [child, floor]})
            else:
                _walk_fonts(child, family, floor, changes, where, preserve_family=preserve_family)
    elif isinstance(value, list):
        for child in value:
            _walk_fonts(child, family, floor, changes, where, preserve_family=preserve_family)


def normalize_page_typography(page: dict, theme: dict, typo: dict, page_no: int = 0) -> list[dict]:
    """Mutates legacy template pages so text follows the pack role font; free-designed pages keep their chosen fontFamily while still raising microscopic text."""
    from .pptd_backend.pptd import resolve_text_style
    styles = (theme or {}).get("textStyles") or {}
    preserve_family = is_free_cover(page) or page.get("layout") == "free" or page.get("designMode") == "free"
    changes = []
    for element in page.get("elements") or []:
        if not isinstance(element, dict):
            continue
        where = {"page": page_no, "elementId": element.get("elementId")}
        if element.get("elementType") == "table":
            _walk_fonts({k: v for k, v in element.items() if k in ("style", "rows")}, typo["body"], typo["table_min"],
                        changes, where, preserve_family=preserve_family)
            continue
        if element.get("elementType") == "chart":
            _walk_fonts(element, typo["body"], typo["label_min"], changes, where, preserve_family=preserve_family)
            continue
        content = element.get("content")
        if not isinstance(content, dict) or not ("text" in content or "paragraphs" in content):
            continue
        resolved = resolve_text_style(content, theme or {})
        try:
            size = float(resolved.get("fontSize") or 18)
        except (TypeError, ValueError):
            continue
        role = text_role(element, content, size, typo, styles)
        family, floor = _family(role, typo), size_floor(role, content.get("text", ""), typo)
        current = str(resolved.get("fontFamily") or SANS)
        if not preserve_family and current != family and "Mono" not in current:
            ref = str(content.get("style", "")).lstrip("$")
            if (styles.get(ref) or {}).get("fontFamily") == family:
                content.pop("fontFamily", None)
            else:
                content["fontFamily"] = family
            changes.append({**where, "fontFamily": [current, family]})
        if size < floor:
            content["fontSize"] = floor
            changes.append({**where, "fontSize": [size, floor]})
        for paragraph in content.get("paragraphs") or []:
            for run in (paragraph.get("runs") or []) if isinstance(paragraph, dict) else []:
                if not isinstance(run, dict):
                    continue
                if not preserve_family and isinstance(run.get("fontFamily"), str) and run["fontFamily"] != family and "Mono" not in run["fontFamily"]:
                    changes.append({**where, "fontFamily": [run["fontFamily"], family]})
                    run["fontFamily"] = family
                if isinstance(run.get("fontSize"), (int, float)) and run["fontSize"] < floor:
                    changes.append({**where, "fontSize": [run["fontSize"], floor]})
                    run["fontSize"] = floor
    return changes


def normalize_theme_typography(theme: dict, typo: dict) -> list[dict]:
    """Theme text styles follow the pack pairing too (a model may edit deck.pptd); table styles use the body font."""
    changes = []
    for name, style in ((theme or {}).get("textStyles") or {}).items():
        if not isinstance(style, dict):
            continue
        role = style_role(name, typo)
        family = _family(role, typo)
        floor = typo["label_min"] if role == "label" else typo["min_font"] if role == "body" else 0
        if style.get("fontFamily", SANS) != family and "Mono" not in str(style.get("fontFamily")):
            changes.append({"textStyle": name, "fontFamily": [style.get("fontFamily"), family]})
            style["fontFamily"] = family
        if isinstance(style.get("fontSize"), (int, float)) and style["fontSize"] < floor:
            changes.append({"textStyle": name, "fontSize": [style["fontSize"], floor]})
            style["fontSize"] = floor
    _walk_fonts((theme or {}).get("tableStyles") or {}, typo["body"], typo["table_min"], changes, {"tableStyles": True})
    return changes


def typography_note(typo: dict) -> str:
    pairing = (f"headings {typo['heading']}, body {typo['body']}" if typo["heading"] != typo["body"]
               else f"{typo['body']} throughout")
    return (f"Fonts are fixed by the pack: {pairing}; big numbers {typo['numbers']}. Do not set fontFamily per "
            f"element (render rewrites it to the role font). Minimum sizes: body text {typo['min_font']:g}pt, "
            f"labels/sources {typo['label_min']:g}pt, tables {typo['table_min']:g}pt; smaller text is raised at "
            "render, so cut words or widen the box instead of shrinking.")


def normalize_project_typography(project_root) -> dict | None:
    """Pack decks only (manifest `style`). Rewrites the manifest theme and page files in place; returns a summary
    for the tool result, or None for default-skeleton decks (their frozen behaviour is untouched)."""
    from .pptd_backend.pptd import load_project
    project = load_project(project_root)
    typo = pack_typography(project.manifest.get("style"))
    if not typo:
        return None
    theme = project.manifest.get("theme") or {}
    theme_changes = normalize_theme_typography(theme, typo)
    if theme_changes:
        data = dict(project.manifest)
        data["theme"] = theme
        project.manifest_path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=1000),
                                         encoding="utf-8")
    changes = []
    for page_no, (_, path, page) in enumerate(project.pages, 1):
        if not isinstance(page, dict) or not page:
            continue
        found = normalize_page_typography(page, theme, typo, page_no)
        if found:
            path.write_text(yaml.safe_dump(page, allow_unicode=True, sort_keys=False, width=1000), encoding="utf-8")
            changes += found
    if not changes and not theme_changes:
        return None
    fonts = [c for c in changes if "fontFamily" in c]
    sizes = [c for c in changes if "fontSize" in c]
    summary = {"fonts": f"headings {typo['heading']}, body {typo['body']}"}
    if fonts:
        summary["fonts_unified"] = (f"{len(fonts)} text element(s) had their own fontFamily and now use the pack "
                                    "font; do not set fontFamily per element")
    if sizes:
        summary["sizes_raised"] = sizes[:10]
        summary["note"] = ("Text below the pack minimum was enlarged; if a raised box now overflows, shorten the text "
                           "or give it more room - do not shrink it again.")
    if theme_changes:
        summary["theme_fixed"] = len(theme_changes)
    return summary


def image_slot(element) -> str | None:
    src = str(element.get("src", "")) if element.get("elementType") == "image" else ""
    if PLACEHOLDER not in src:
        return None
    return ("image: set src to a real image saved inside this project (e.g. media/xxx.jpg from fetch_url/web_search "
            "download) and view it first; if there is no suitable real image, delete this element (and its overlay) "
            "or use another layout. " + src)


def data_slot(element) -> str:
    """Tables/charts in pack layouts carry 【待填…】 cells, categories and series names; tell the model to write them."""
    hints = sorted({m for m in re.findall(r"【待填[^】]*】", json.dumps(element, ensure_ascii=False))})[:6]
    if element.get("elementType") == "table":
        return (f"table: patch the COMPLETE 'rows' list ({len(element.get('rows') or [])} rows incl. header; each cell "
                "{text: ...}) with real or clearly labelled example values; add/remove rows as needed and update rowHeights. "
                "Lists are replaced whole. Placeholders to replace: " + " ".join(hints))
    return ("chart: patch data: {cols: [...], rows: [[类别, 数值], ...]} with real or clearly labelled example values and "
            "series [{type, name, encode}] with a real series name and unit; the template's numbers are placeholders, never "
            "keep them. Lists are replaced whole. Placeholders to replace: " + " ".join(hints))



DARK_VISUAL_CUE = re.compile(r"(?:深色|暗色|暗底|黑底|深底|聚光|暗黑|\bdark\b|\bspotlight\b|\bobsidian\b)", re.I)
LIGHT_VISUAL_CUE = re.compile(r"(?:浅色|浅底|白底|清透|亮底|\blight\b|\bivory\b)", re.I)
SHOWCASE_SPOTLIGHT_STYLES = ("business-stage", "tech-engineering", "brand-creative")
DARK_BOOKEND_STYLES = ("business-stage", "tech-engineering", "management-report",
                       "education-training", "brand-creative", "analysis-decision")


def _assign_page_tones(style: str, theme: str, pages: list[dict]) -> list[str]:
    """Resolve each free-canvas page's initial tone ('dark'|'light') so Keynote Spotlight Rhythm is
    baked directly into the initialized .page files instead of relying on the model to remember later."""
    base_tone = "dark" if theme == "dark" else "light"
    tones: list[str] = []
    explicit_tone: list[bool] = []
    for plan in pages:
        kind = plan.get("type")
        req = plan.get("tone")
        cue_text = f"{plan.get('visual', '')} {plan.get('budget', '')}"
        if req in ("dark", "light"):
            tones.append(req)
            explicit_tone.append(True)
        elif DARK_VISUAL_CUE.search(cue_text) and not LIGHT_VISUAL_CUE.search(cue_text):
            tones.append("dark")
            explicit_tone.append(True)
        elif LIGHT_VISUAL_CUE.search(cue_text) and not DARK_VISUAL_CUE.search(cue_text):
            tones.append("light")
            explicit_tone.append(True)
        elif base_tone == "dark":
            tones.append("dark")
            explicit_tone.append(False)
        else:
            if kind in ("cover", "divider", "end") and style in DARK_BOOKEND_STYLES:
                tones.append("dark")
            else:
                tones.append("light")
            explicit_tone.append(False)

    # Seed balanced Keynote Spotlight dark slides on light-base showcase decks when the plan didn't assign 2+ already.
    if base_tone == "light" and style in SHOWCASE_SPOTLIGHT_STYLES:
        content_idx = [i for i, p in enumerate(pages) if p.get("type") == "content"]
        dark_content = [i for i in content_idx if tones[i] == "dark"]
        locked_light = [i for i in content_idx if explicit_tone[i] and tones[i] == "light"]
        if len(content_idx) >= 5 and len(dark_content) < 2 and len(locked_light) < len(content_idx):
            target = max(2, min(4, round(len(content_idx) * 0.35)))
            end_is_dark = bool(pages) and tones[-1] == "dark"
            eligible = [
                pos for pos, idx in enumerate(content_idx)
                if not explicit_tone[idx]
                and idx > 0 and tones[idx - 1] != "dark"
                and not (end_is_dark and idx == len(pages) - 2)
            ]
            chosen = set(dark_content)
            need = target - len(chosen)
            if need > 0 and eligible:
                # Evenly space spotlight slots across eligible positions while avoiding consecutive dark pages.
                step = len(eligible) / float(need + 1)
                picks: list[int] = []
                for k in range(1, need + 1):
                    cand = eligible[min(len(eligible) - 1, round(step * k))]
                    idx = content_idx[cand]
                    if idx not in chosen and all(abs(idx - c) >= 2 for c in chosen):
                        picks.append(idx)
                        chosen.add(idx)
                if len(chosen) < target:
                    for pos in eligible:
                        idx = content_idx[pos]
                        if idx not in chosen and all(abs(idx - c) >= 2 for c in chosen):
                            picks.append(idx)
                            chosen.add(idx)
                            if len(chosen) >= target:
                                break
                for idx in picks:
                    tones[idx] = "dark"
    return tones


def _write_pack_page(
    target: Path,
    pack: dict[str, Any],
    plan: dict[str, Any],
    layout: str,
    tone: str,
    base_tone: str,
    index: int,
    total: int,
    title: str,
    chapters: list[str],
    chapter_no: int,
    chapter_name: str | None,
    free_mode: bool,
    display_path: str | None,
) -> tuple[str, dict[str, Any], int, str | None]:
    spec = pack["layouts"][layout]
    prefix = (display_path or target.name).rstrip("/")
    is_blank_free = (layout == "free") and (free_mode or not plan.get("layout"))
    if is_blank_free:
        kind = plan["type"]
        if kind == "divider":
            chapter_no += 1
            chapter_name = plan["title"]
        bg_token = "$bg" if tone == base_tone else "$alt_bg"
        page_obj: dict[str, Any] = {
            "designMode": "free",
            "layout": "free",
            "pageType": kind,
            "headerless": True,
            "title": plan["title"],
            "background": {"type": "solid", "color": bg_token},
            "elements": [],
        }
        intent = {k: plan[k] for k in ("reader_task", "budget", "visual") if plan.get(k)}
        if intent:
            page_obj["intent"] = intent
        page = yaml.safe_dump(page_obj, allow_unicode=True, sort_keys=False, width=1000)
        name = f"pages/{index:02d}-free.page" if plan.get("layout") == "free" else f"pages/{index:02d}-{kind}.page"
        (target / name).write_text(page, encoding="utf-8")
        slots: dict[str, Any] = {}
        if kind == "toc" and chapters:
            slots["chapters_verbatim"] = f"Include all {len(chapters)} chapters verbatim (page 2 right after cover): {chapters}"
        return name, {
            "page": index,
            "file": f"{prefix}/{name}",
            "type": kind,
            "layout": "free",
            "designMode": "free",
            "tone": tone,
            "bg": bg_token,
            "budget": spec["budget"],
            "slots": slots,
        }, chapter_no, chapter_name
    page = (pack["root"] / "pages" / spec["file"]).read_text(encoding="utf-8")
    page = re.sub(r"'\d\d / \d\d'", f"'{index:02d} / {total:02d}'", page)
    if spec["pageType"] == "any":
        page = page.replace("pageType: content", f"pageType: {plan['type']}", 1)
    if plan["type"] == "divider":
        chapter_no += 1
        chapter_name = plan["title"]
        page = _set_text(page, "chapter-no", f"{chapter_no:02d}")
    if plan["type"] == "content" and not spec.get("headerless") and "elementId: kicker," in page:
        page = _set_text(page, "kicker", f"{chapter_no:02d} · {chapter_name}" if chapter_name else title)
    page = _set_text(page, "title", plan["title"])
    page = page.replace("pageType: ", f"layout: {layout}\npageType: ", 1)
    intent = {k: plan[k] for k in ("reader_task", "budget", "visual") if plan.get(k)}
    if intent:
        page = page.rstrip("\n") + "\nintent: " + json.dumps(intent, ensure_ascii=False) + "\n"
    name = f"pages/{index:02d}-{layout}.page"
    (target / name).write_text(page, encoding="utf-8")
    slots = {}
    for element in yaml.safe_load(page)["elements"]:
        if isinstance(element.get("content"), dict) and PLACEHOLDER in str(element["content"].get("text", "")):
            slots[element["elementId"]] = element["content"]["text"]
        elif image_slot(element):
            slots[element["elementId"]] = image_slot(element)
        elif element.get("elementType") in ("table", "chart") and PLACEHOLDER in json.dumps(element, ensure_ascii=False):
            slots[element["elementId"]] = data_slot(element)
    return name, {
        "page": index,
        "file": f"{prefix}/{name}",
        "type": plan["type"],
        "layout": layout,
        "budget": spec["budget"],
        "slots": slots,
    }, chapter_no, chapter_name


def _pack_next_guidance(style: str, pack: dict[str, Any], summary: list[dict[str, Any]], chosen_preset: str | None) -> str:
    if not all(p.get("designMode") == "free" for p in summary):
        return str(pack["next"])
    dark_pages = [p["page"] for p in summary if p.get("tone") == "dark"]
    spotlight_hint = (
        f" Initial page polarity is pre-assigned in each .page file (dark slides: {dark_pages}). "
        "KEEP this alternating Keynote Spotlight rhythm! On light slides ($bg + pure-white $panel), carry your 2–3 "
        "signature theme colours visibly (60% clean canvas + 25–30% $primary/$secondary structural blocks/charts/pills + "
        "10–15% $accent/$vivid key numbers/badges/highlights — NEVER plain black-and-white!). On dark spotlight slides "
        "($alt_bg + $alt_panel + $alt_ink), unleash $vivid/$alt_accent on giant numbers, callouts and dividers."
        if style in SHOWCASE_SPOTLIGHT_STYLES
        else " Carry your 2–3 signature theme colours consistently across EVERY content page (60% crisp $bg/$panel + "
        "25–30% $primary/$secondary charts/headers/anchors + 10–15% $accent/$vivid highlights & key metrics) — never let "
        "middle slides fade into plain white-and-gray!"
    )
    return (
        f"Free-canvas deck initialized for theme '{style}' ({pack['name']})"
        + (f" with curated Best-Match 2–3 colour palette '{chosen_preset}'" if chosen_preset else "")
        + ". Use the returned palette_tokens ($bg/$panel/$line/$ink/$muted/$primary/$secondary/$accent/$vivid and "
        "contrast-polarity $alt_bg/$alt_panel/$alt_line/$alt_ink/$alt_muted/$alt_accent) directly."
        + spotlight_hint
        + " Design each .page cleanly with write_file (batch 3-4 pages per turn) following the theme's visual identity "
        "and references/aesthetics.md. Match the exact item count of the material (never pad a fake 03 for 2 items). "
        "Keep TOC (if used) on page 2 matching body chapter titles verbatim. Use connect lines with high-contrast "
        "border: {color: ..., width: 1.5} for flowcharts/diagrams. "
        "Render with render_pptd, visually inspect overview + full pages (verify your 2–3 theme colours read unmistakably "
        "across ALL pages in overview.png!), and refine what you see."
    )


def init_pack_deck(
    target: Path,
    title: str,
    pages: list[dict[str, Any]],
    style: str,
    theme: str | None = None,
    display_path: str | None = None,
    palette: dict[str, Any] | None = None,
) -> dict[str, Any]:
    pack = load_pack(style)
    if target.exists() and any(target.iterdir()):
        raise ValueError("init_deck target must be a new or empty directory")
    if not pages:
        raise ValueError("Plan at least one page")
    layouts, themes = pack["layouts"], pack["themes"]
    theme = theme or pack["default_theme"]
    if theme not in themes:
        raise ValueError(f"theme must be one of {sorted(themes)} for style '{style}'")
    total = len(pages)
    if total >= 4 and (pages[0].get("type") != "cover" or pages[-1].get("type") != "end"):
        raise ValueError("A deck of 4+ pages starts with a cover page and ends with an end page. Add them to the plan.")
    resolved_layouts: list[str] = []
    for index, plan in enumerate(pages, 1):
        layout = plan.get("layout") or "free"
        if layout not in layouts:
            raise ValueError(
                f"page {index}: style '{style}' layout '{layout}' not in {sorted(layouts)} "
                "(omit layout or use 'free' for blank-canvas free design)"
            )
        if layouts[layout]["pageType"] not in ("any", plan.get("type")):
            raise ValueError(
                f"page {index}: layout '{layout}' is a {layouts[layout]['pageType']} page, "
                f"so type must be '{layouts[layout]['pageType']}'"
            )
        if not plan.get("title"):
            raise ValueError(f"page {index}: title is required")
        resolved_layouts.append(layout)
    (target / "pages").mkdir(parents=True, exist_ok=True)
    chapters = [p["title"] for p in pages if p.get("type") == "divider"]
    files: list[str] = []
    summary: list[dict[str, Any]] = []
    chapter_no, chapter_name = 0, None
    free_mode = os.getenv("PPT_DESIGN_MODE", "free").strip().lower() != "template"
    page_tones = _assign_page_tones(style, theme, pages)
    base_tone = "dark" if theme == "dark" else "light"
    for index, (plan, layout, tone) in enumerate(zip(pages, resolved_layouts, page_tones), 1):
        name, item, chapter_no, chapter_name = _write_pack_page(
            target, pack, plan, layout, tone, base_tone, index, total, title,
            chapters, chapter_no, chapter_name, free_mode, display_path,
        )
        files.append(name)
        summary.append(item)
    manifest = (pack["root"] / themes[theme]).read_text(encoding="utf-8")
    manifest = manifest.replace("title: 【待填：演示标题】", f"title: {_quote(title)}\nstyle: {style}")
    manifest = manifest[: manifest.index("totalPages:")] + yaml.safe_dump(
        {"totalPages": total, "pages": files}, allow_unicode=True, sort_keys=False
    )
    notes: list[str] = []
    all_free = all(p.get("designMode") == "free" for p in summary)
    chosen_preset = None
    if not palette and all_free:
        preset = pick_curated_palette(style)
        if preset:
            chosen_preset = preset["name"]
            colors = apply_curated_preset(yaml.safe_load(manifest)["theme"]["colors"], preset)
            manifest = _update_manifest_colors(manifest, colors)
    elif palette:
        colors, notes = apply_palette(yaml.safe_load(manifest)["theme"]["colors"], palette)
        manifest = _update_manifest_colors(manifest, colors)
    else:
        colors = yaml.safe_load(manifest)["theme"]["colors"]
        if "vivid" not in colors:
            manifest = _update_manifest_colors(manifest, {"vivid": colors.get("alt_accent") or colors.get("accent", "#FF6B2B")})
    (target / "deck.pptd").write_text(manifest, encoding="utf-8")
    tokens = yaml.safe_load(manifest)["theme"]
    result: dict[str, Any] = {
        "project": str(target),
        "style": style,
        "theme": theme,
        "pages": summary,
        "palette_tokens": tokens["colors"],
        "text_styles": sorted(tokens["textStyles"]),
        "typography": typography_note(pack_typography(style)),
        "next": _pack_next_guidance(style, pack, summary, chosen_preset),
    }
    if chosen_preset:
        result["palette_preset"] = chosen_preset
    if chapters:
        result["chapters"] = chapters
    if palette:
        result["palette"] = {"requested": palette, "notes": notes} if notes else {"requested": palette}
    return result


from .style_palettes import (  # noqa: E402
    CURATED_PALETTES,
    _chromatic,
    _hexrgb,
    _hsl,
    _hue_diff_deg,
    _luminance,
    _mix,
    _readable,
    _rgb,
    _update_manifest_colors,
    apply_curated_preset,
    apply_palette,
    contrast,
    pick_curated_palette,
)
from .style_checks import (  # noqa: E402
    FOOTER_IDS,
    PAGE_TYPES,
    REQUIRED_CHECKS,
    SLOT_LIMIT,
    TOKEN,
    WHOLE_BRACKET,
    _edge_matches,
    _hex,
    _overlap,
    _strings,
    _text_elements,
    all_packs,
    cover_blend_issues,
    pack_problems,
    significance_issues,
    slot_capacity,
    stage_issues,
)
