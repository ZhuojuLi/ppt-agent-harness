"""Tool schemas and ToolRuntime facade (backward-compatible re-exports across domain mixins)."""
from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from . import web_search as websearch
from .content_map import _is_page_number as is_page_number
from .content_map import _number_text as number_text
from .content_map import (
    apply_authorized_restyle_changes,
    compare_mapped,
    data_numbers,
    inventory,
    normalized,
    validate_mapping,
)
from .cover_design import GUIDANCE as COVER_GUIDANCE
from .cover_design import choose_direction, prepare_cover
from .cover_design import enabled as free_cover_enabled
from .deck_init import init_deck
from .edit_ops import (
    assemble_pages,
    density_issues,
    diagram_issues,
    layout_provenance_issues,
    rebuild_assets,
    replace_rich_text,
    volume_plan,
)
from .edit_policy import edit_guidance
from .expand_plan import restructure_issues
from .generation import is_pack_page, select_generation
from .image_ops import recolor_image as recolor_image_file
from .merge import merge_pages
from .page_data import (
    CELL_STYLE_KEYS,
    GEOMETRY_NOTE,
    TABLE_KEY_ALIASES,
    _apply_row_styles,
    _compact_element_for_edit,
    _dump_plain,
    _element_brief,
    _element_text,
    _inherit_cell_styles,
    _normalize_table_update,
    _PlainDumper,
    _table_cell_sizes,
)
from .pptd import check as check_pptd_project
from .pptd import render_project as render_pptd_project
from .pptd_backend.convert import convert_pptx
from .pptd_backend.pptd import load_project
from .presentation import (
    access_date_issues,
    compare_content,
    compare_untouched,
    inspect_deck,
    layout_audit,
    render_deck,
)
from .process import run_process
from .render_checks import new_issues
from .shrink_checks import kept_visual_issues, structure_issues
from .storage import atomic_json, digest
from .style_packs import enabled_packs, init_pack_deck, load_pack, normalize_project_typography
from .tool_schemas import (
    MAX_PAGE_FETCHES,
    MAX_WEB_SEARCHES,
    PACK_RESEARCH_NOTE,
    PAGES,
    PATH,
    RESEARCH_PLANNING,
    STRING,
    STYLE_DECK_FIELDS,
    STYLE_PAGE_FIELDS,
    TOOL_SCHEMAS,
    schema,
)
from .tools_delivery import ToolDeliveryMixin
from .tools_edit import ToolEditMixin
from .tools_io import ToolIOMixin
from .tools_patch import ToolPatchMixin
from .tools_render import ToolRenderMixin


class ToolRuntime(ToolIOMixin, ToolEditMixin, ToolPatchMixin, ToolRenderMixin, ToolDeliveryMixin):
    """Unified tool dispatcher shared by creation and controlled-edit chains."""

    def __init__(self, workspace: str | Path, config: Any, state: dict[str, Any], skills: Any, session: Any) -> None:
        self.workspace = Path(workspace).resolve()
        self.config, self.state, self.skills, self.session = config, state, skills, session
        self.deadline = float("inf")
        self._path_notes: list[str] = []


__all__ = [
    "CELL_STYLE_KEYS",
    "COVER_GUIDANCE",
    "GEOMETRY_NOTE",
    "MAX_PAGE_FETCHES",
    "MAX_WEB_SEARCHES",
    "PACK_RESEARCH_NOTE",
    "PAGES",
    "PATH",
    "RESEARCH_PLANNING",
    "STRING",
    "STYLE_DECK_FIELDS",
    "STYLE_PAGE_FIELDS",
    "TABLE_KEY_ALIASES",
    "TOOL_SCHEMAS",
    "ToolRuntime",
    "_PlainDumper",
    "_apply_row_styles",
    "_compact_element_for_edit",
    "_dump_plain",
    "_element_brief",
    "_element_text",
    "_inherit_cell_styles",
    "_normalize_table_update",
    "_table_cell_sizes",
    "access_date_issues",
    "apply_authorized_restyle_changes",
    "assemble_pages",
    "atomic_json",
    "check_pptd_project",
    "choose_direction",
    "compare_content",
    "compare_mapped",
    "compare_untouched",
    "convert_pptx",
    "data_numbers",
    "date",
    "density_issues",
    "diagram_issues",
    "digest",
    "edit_guidance",
    "enabled_packs",
    "free_cover_enabled",
    "init_deck",
    "init_pack_deck",
    "inspect_deck",
    "inventory",
    "is_pack_page",
    "is_page_number",
    "kept_visual_issues",
    "layout_audit",
    "layout_provenance_issues",
    "load_pack",
    "load_project",
    "merge_pages",
    "new_issues",
    "normalize_project_typography",
    "normalized",
    "number_text",
    "prepare_cover",
    "rebuild_assets",
    "recolor_image_file",
    "render_deck",
    "render_pptd_project",
    "replace_rich_text",
    "restructure_issues",
    "run_process",
    "schema",
    "select_generation",
    "structure_issues",
    "validate_mapping",
    "volume_plan",
    "websearch",
]
