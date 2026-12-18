"""Model-facing edit guidance. These descriptions do not define acceptance thresholds."""
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class EditGuidance:
    guide: str
    route: str
    accounting: str
    feedback: str
    completion: str


_SOURCE_FEEDBACK = (
    "content_check compares against the ORIGINAL deck (source_page = ORIGINAL page); unregistered loss of "
    "original content BLOCKS delivery. Verify key figures, units, charts and meaning on the rendered slide images."
)
_FREE_EDIT_ACCOUNTING = (
    "No line-by-line record_changes or review_content paperwork is required for wording rewrites, but delivery "
    "runs a BLOCKING preservation check: every original line needs an audited destination. set_content_map is "
    "required (also for free-form rebuilds); register user-authorized cuts/rewrites with record_changes "
    "(exact source quote + reason). Summarize major cuts, restructuring or additions in deliver.summary."
)
_SHRINK_ACCOUNTING = (
    "No line-by-line record_changes or review_content paperwork is required for authorized cuts, but "
    "set_content_map page destinations are still required before delivery. Kept figures and table numbers must "
    "match the original exactly (changed table numbers block delivery). Summarize material cuts in deliver.summary."
)


def edit_guidance(state) -> Any:
    """Select concise, non-prescriptive instructions; methods and layouts stay with the model."""
    context = state.get("editing") or {}
    policy = context.get("policy", "restyle")
    if policy == "shrink":
        return EditGuidance(
            "references/shrink.md",
            "Shrink: read and inspect the original deck first (import_pptx + view baseline overview). "
            "You decide the best grouping, content prioritization and page design for the target page count. "
            "You may use assemble_pages as a starting point OR write cleaner redesigned .page files freely "
            "(keeping harmony with the deck's visual identity or improving readability). "
            "Do NOT feel forced to keep dense tables as tables: reorganize into flowcharts (using connect lines), "
            "timelines, KPI highlights, or crisp structured takeaways whenever clearer and cleaner. "
            "Never invent facts, figures, roles or steps not in the original.",
            _SHRINK_ACCOUNTING,
            "Review rendered images visually to fix clipping, overlap, low contrast or crowded slides. "
            "Ensure retained figures match the original accurately.",
            "Render, visually inspect the slides (fix any real visual defects), record visual review, then deliver.",
        )
    if policy == "expand":
        return EditGuidance(
            "references/editing.md",
            "Expand: read and inspect the original deck first (import_pptx + view baseline overview). "
            "You decide how to expand and reorganize to the target page count: split dense pages by distinct sub-topics, "
            "re-compose crowded tables/prose into visual diagrams (connect lines), timelines, KPI breakdowns, comparisons or "
            "concrete scenario walkthroughs. assemble_pages is optional — you may freely design clean .page files. "
            "CRITICAL anti-padding rules: NEVER split one page into two half-empty twin pages with identical titles or "
            "duplicated tables! Every slide must have its own distinct title, distinct visual layout and balanced full-canvas "
            "weight (never leave half a slide blank). If adding a TOC, put it on page 2 matching body chapter titles verbatim. "
            "Preserve original facts/figures/notes, and avoid inventing fake numbered items.",
            _FREE_EDIT_ACCOUNTING,
            "Review rendered images visually for hierarchy, balance, contrast, chart legibility and factual fidelity.",
            "Render, visually inspect the slides (fix any real visual defects), record visual review, then deliver.",
        )
    if policy == "rewrite":
        return EditGuidance(
            "references/editing.md",
            "Rewrite / Condense / Audience Adaptation: inspect the original deck first, then boldly rewrite "
            "within the user's goal. If asked to make sentences shorter and easier to present ('改短更好讲'), "
            "substantially cut redundant prose (aim for crisp spoken bullets/phrases, often 35-60% fewer words) "
            "and restructure dense paragraphs into clean visual hierarchy — while preserving exact core facts, "
            "numbers, units and logic. Keep original speaker notes unless asked to change them.",
            _FREE_EDIT_ACCOUNTING,
            "Inspect the actual rendered slides to verify the rewritten text is genuinely shorter, clearer, "
            "well-spaced and faithful to the original meaning.",
            "Render, visually inspect the slides, record visual review, then deliver.",
        )
    return EditGuidance(
        "references/editing.md",
        "Restyle: keep original content and page count. For general 统一版式/美化/去花哨, you may rebuild cleanly "
        "(init_deck with free canvas or style) while keeping all original facts, tables, charts and notes. "
        "For explicit keep_layout recoloring or local edits, touch only the authorized targets.",
        "Preserve original facts, figures, tables, charts and speaker notes. Delivery BLOCKS any unregistered "
        "loss of original text; register user-authorized local rewrites/omissions with record_changes "
        "(exact source quote + reason, restyle included). For local --edit-pages tasks, never touch frozen pages.",
        _SOURCE_FEEDBACK,
        "Render, visually inspect the slides, record visual review, then deliver.",
    )


def editing_prompt(state) -> Any:
    guidance = edit_guidance(state)
    return (
        "Read the actual PPTX with inspect_pptx and render it with render_pptx. The configured edit policy "
        "sets the goal below; read " + guidance.guide + ".\n"
        + guidance.route + "\n"
        "You have full freedom over layout and visual form (flowcharts with connect lines, KPI callouts, "
        "timelines, clean tables, split layouts) — choose what communicates the material best rather than "
        "mechanically copying weak original layouts. Use read_pptd(path, page) to inspect imported elements "
        "when needed. Use visual inspection (render_pptd + view_image) as your primary quality loop.\n"
        + guidance.accounting + "\n"
        "Before delivery: " + guidance.completion + "\n"
        "Do not modify internal session files.\n"
    )


def edit_tool_description(name, state) -> Any:
    """Keep tool descriptions aligned with the delivery preservation gate."""
    context = state.get("editing") or {}
    if not context.get("policy"):
        return None
    if name == "record_changes":
        if context.get("policy") == "shrink":
            return ("Optional for authorized cuts; changed numbers in KEPT tables and unreadable text still block "
                    "delivery. " + edit_guidance(state).accounting)
        return ("Register user-authorized cuts/rewrites (exact source quote + reason); unregistered content loss "
                "blocks delivery. Ordinary wording polishing needs no registration. " + edit_guidance(state).accounting)
    if name == "review_content":
        return "Optional semantic self-review; the blocking delivery gate is content preservation, not this review."
    return None
