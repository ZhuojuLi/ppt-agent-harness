from __future__ import annotations

import difflib
from pathlib import Path
from typing import Any

from .common import copy_tree, digest, files, tree_hash, write
from .config import document_path


def make_candidate(parent: Path, destination: Path, proposal: dict, allowed: list[str], budget: dict,
                   baseline: Path) -> Any:
    edits = proposal.get("edits")
    if not isinstance(proposal.get("hypothesis"), str) or not proposal["hypothesis"].strip():
        raise ValueError("Proposal needs a nonempty hypothesis")
    if not isinstance(edits, list) or not 1 <= len(edits) <= 4:
        raise ValueError("Proposal needs 1–4 exact document edits")
    replacements = {}
    total = 0
    for edit in edits:
        if not isinstance(edit, dict) or set(edit) != {"path", "old", "new"}:
            raise ValueError("Each edit must contain exactly path/old/new")
        name = document_path(edit["path"])
        if name not in allowed:
            raise ValueError(f"Document is not allowlisted: {name}")
        old, new = edit["old"], edit["new"]
        if not isinstance(old, str) or not old or not isinstance(new, str) or old == new:
            raise ValueError("Edit needs a nonempty unique old string and a changed new string")
        total += len(old) + len(new)
        text = replacements.get(name, (parent / name).read_text())
        if text.count(old) != 1:
            raise ValueError(f"Old text must match exactly once: {name}")
        replacements[name] = text.replace(old, new, 1)
    if total > budget["max_edit_chars"]:
        raise ValueError("Proposal exceeds edit character budget")
    for _name, text in replacements.items():
        if len(text) > budget["max_document_chars"]:
            raise ValueError("Candidate document exceeds size budget")
    growth = sum(max(0, len(replacements.get(name, (parent/name).read_text())) - len((baseline/name).read_text())) for name in allowed)
    if growth > budget["max_growth_chars"]:
        raise ValueError("Candidate exceeds cumulative growth budget")
    copy_tree(parent, destination)
    for name, text in replacements.items():
        (destination / name).write_text(text, encoding="utf-8")
    verify_candidate(baseline, destination, allowed)
    patch = "".join("".join(difflib.unified_diff((parent/name).read_text().splitlines(True), text.splitlines(True),
                                                fromfile=f"a/{name}", tofile=f"b/{name}"))
                    for name, text in sorted(replacements.items()))
    (destination.parent / "changes.patch").write_text(patch)
    meta = {"hypothesis": proposal["hypothesis"], "parent_sha256": tree_hash(parent),
            "candidate_sha256": tree_hash(destination), "changed_documents": sorted(replacements),
            "edits_chars": total, "growth_chars": growth}
    write(destination.parent / "candidate.json", meta)
    return meta


def verify_candidate(baseline, candidate, allowed) -> None:
    a, b = files(baseline), files(candidate)
    if set(a) != set(b):
        raise ValueError("Candidate file set differs from frozen generator")
    if any(a[name] != b[name] for name in a.keys() - set(allowed)):
        raise ValueError("Candidate changed a file outside the document allowlist")


def export_candidate(baseline, candidate, destination, allowed) -> Any:
    verify_candidate(baseline, candidate, allowed)
    destination.mkdir(parents=True, exist_ok=False)
    changes, chunks = [], []
    for name in allowed:
        if digest(baseline/name) == digest(candidate/name):
            continue
        target = destination / "documents" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((candidate/name).read_bytes())
        chunks.extend(difflib.unified_diff((baseline/name).read_text().splitlines(True), (candidate/name).read_text().splitlines(True),
                                         fromfile=f"a/{name}", tofile=f"b/{name}"))
        changes.append({"path": name, "before_sha256": digest(baseline/name), "after_sha256": digest(candidate/name)})
    (destination/"changes.patch").write_text("".join(chunks))
    write(destination/"manifest.json", {"baseline_sha256": tree_hash(baseline), "candidate_sha256": tree_hash(candidate),
                                       "documents": changes, "production_applied": False})
    return changes
