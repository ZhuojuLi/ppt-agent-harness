"""Replace selected slides by cloning their OOXML dependency closures into the original ZIP."""
from __future__ import annotations

import posixpath
import uuid
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from .presentation import P, _ordered_slides, compare_untouched

CT = "{http://schemas.openxmlformats.org/package/2006/content-types}"


def merge_pages(original: Path, replacement: Path, pages: list[int], output: Path) -> dict[str, Any]:
    if output.resolve() in {original.resolve(), replacement.resolve()}:
        raise ValueError("Output must be a separate file")
    with zipfile.ZipFile(original) as before, zipfile.ZipFile(replacement) as source:
        old, new = _ordered_slides(before), _ordered_slides(source)
        if len(pages) != len(new) or len(set(pages)) != len(pages) or any(p < 1 or p > len(old) for p in pages):
            raise ValueError("Replacement must contain exactly one page per target, in target order")
        old_size = ET.fromstring(before.read("ppt/presentation.xml")).find(P + "sldSz").attrib
        new_size = ET.fromstring(source.read("ppt/presentation.xml")).find(P + "sldSz").attrib
        if any(old_size.get(k) != new_size.get(k) for k in ("cx", "cy")):
            raise ValueError("Replacement canvas must match the original PPTX")
        prefix = "ppt/pptagent-" + uuid.uuid4().hex + "/"
        mapping = {name: old[page - 1] for name, page in zip(new, pages)}
        blobs, names = {}, set(source.namelist())

        def clone(name) -> Any:
            destination = mapping.setdefault(name, prefix + name)
            if destination in blobs:
                return destination
            blobs[destination] = source.read(name)
            relpath = posixpath.join(posixpath.dirname(name), "_rels", posixpath.basename(name) + ".rels")
            if relpath in names:
                relationships = ET.fromstring(source.read(relpath))
                for rel in relationships:
                    if rel.attrib.get("TargetMode") == "External":
                        continue
                    target = rel.attrib["Target"]
                    target = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join(posixpath.dirname(name), target))
                    rel.set("Target", posixpath.relpath(clone(target), posixpath.dirname(destination)))
                dest_rel = posixpath.join(posixpath.dirname(destination), "_rels", posixpath.basename(destination) + ".rels")
                blobs[dest_rel] = ET.tostring(relationships, encoding="utf-8", xml_declaration=True)
            return destination

        for root in new:
            clone(root)
        types = ET.fromstring(before.read("[Content_Types].xml"))
        existing_parts = {n.attrib.get("PartName") for n in types}
        existing_extensions = {n.attrib.get("Extension"): n.attrib.get("ContentType") for n in types}
        for item in ET.fromstring(source.read("[Content_Types].xml")):
            if item.tag == CT + "Override":
                name = item.attrib["PartName"].lstrip("/")
                if name in mapping:
                    part = "/" + mapping[name]
                    if part not in existing_parts:
                        ET.SubElement(types, CT + "Override", PartName=part, ContentType=item.attrib["ContentType"])
                        existing_parts.add(part)
            elif item.tag == CT + "Default":
                ext, kind = item.attrib["Extension"], item.attrib["ContentType"]
                if ext not in existing_extensions:
                    ET.SubElement(types, CT + "Default", Extension=ext, ContentType=kind)
                    existing_extensions[ext] = kind
                elif existing_extensions[ext] != kind:
                    raise ValueError(f"Conflicting package content type for extension: {ext}")
        blobs["[Content_Types].xml"] = ET.tostring(types, encoding="utf-8", xml_declaration=True)
        output.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as target:
            for item in before.infolist():
                target.writestr(item, blobs.pop(item.filename, before.read(item.filename)))
            for name, data in blobs.items():
                target.writestr(name, data)
    result = compare_untouched(original, output, pages)
    if not result["ok"]:
        raise ValueError(f"Untouched slide preservation failed: {result}")
    return {"ok": True, "pptx": str(output), "replaced_pages": pages, "scope_check": result}
