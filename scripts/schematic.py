#!/usr/bin/env python3
"""Deterministic, layered relationship schematics with provenance and edit audits."""
from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import json
import math
import os
import re
import struct
import sys
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path

SCHEMA_VERSION = 1
GENERATOR_VERSION = "1.0.0"
RELATION_TYPES = {"contains", "parallel", "sequence", "upstream_downstream", "causal"}
EDGE_TYPES = RELATION_TYPES - {"contains"}
DIRECTIONS = {"forward", "reverse", "both", "none"}
ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]*$")
SVG_NS = "http://www.w3.org/2000/svg"
INKSCAPE_NS = "http://www.inkscape.org/namespaces/inkscape"
FONT_FAMILY = os.environ.get("SCHEMATIC_FONT_FAMILY", "Microsoft YaHei" if os.name == "nt" else "Noto Sans CJK SC")
TYPE_LABELS = {
    "parallel": "并列 / Parallel",
    "sequence": "时序 / Sequence",
    "upstream_downstream": "上下游 / Upstream–downstream",
    "causal": "因果 / Causal",
}
TYPE_COLORS = {
    "parallel": "#64748B",
    "sequence": "#2563EB",
    "upstream_downstream": "#0F766E",
    "causal": "#C2410C",
}


class SpecError(ValueError):
    """An input model cannot be interpreted without guessing."""


def read_json(path: str | Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path: str | Path, value) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def extract_spec(document: dict) -> dict:
    return copy.deepcopy(document.get("schematic", document))


def _valid_id(value, field: str) -> str:
    if not isinstance(value, str) or not ID_RE.fullmatch(value):
        raise SpecError(f"{field} must match {ID_RE.pattern}: {value!r}")
    return value


def _ratio(value, field: str):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise SpecError(f"{field} must be a finite positive number or null")
    return value


def validate_spec(spec: dict) -> dict:
    if not isinstance(spec, dict) or spec.get("schema_version") != SCHEMA_VERSION:
        raise SpecError(f"schematic.schema_version must be {SCHEMA_VERSION}")
    spec = copy.deepcopy(spec)
    spec["title"] = str(spec.get("title") or "Relationship schematic")
    spec["orientation"] = spec.get("orientation", "LR")
    if spec["orientation"] not in {"LR", "TB"}:
        raise SpecError("orientation must be LR or TB")
    sources = spec.get("sources")
    if not isinstance(sources, list) or not sources:
        raise SpecError("sources must be a non-empty list")
    source_ids = set()
    for source in sources:
        sid = _valid_id(source.get("id"), "source.id")
        if sid in source_ids:
            raise SpecError(f"duplicate source id: {sid}")
        source_ids.add(sid)
        if not source.get("path") or not source.get("type"):
            raise SpecError(f"source {sid} requires path and type")
    entities = spec.get("entities")
    if not isinstance(entities, list) or not entities:
        raise SpecError("entities must be a non-empty list")
    by_id = {}
    for entity in entities:
        eid = _valid_id(entity.get("id"), "entity.id")
        if eid in by_id:
            raise SpecError(f"duplicate entity id: {eid}")
        entity["kind"] = entity.get("kind", "entity")
        if entity["kind"] not in {"entity", "group", "panel"}:
            raise SpecError(f"unsupported entity kind: {entity['kind']}")
        if not isinstance(entity.get("label"), str) or not entity["label"].strip():
            raise SpecError(f"entity {eid} requires a non-empty label")
        entity["unit"] = str(entity.get("unit", ""))
        entity["relative_ratio"] = _ratio(entity.get("relative_ratio"), f"entity {eid}.relative_ratio")
        entity["source_refs"] = list(entity.get("source_refs", []))
        if not entity["source_refs"]:
            raise SpecError(f"entity {eid} has no source_refs")
        for ref in entity["source_refs"]:
            if str(ref).split("#", 1)[0] not in source_ids:
                raise SpecError(f"entity {eid} has unknown source ref: {ref}")
        if entity["kind"] == "panel" and not entity.get("panel_label"):
            raise SpecError(f"panel {eid} requires panel_label")
        by_id[eid] = entity
    relationships = spec.get("relationships", [])
    if not isinstance(relationships, list):
        raise SpecError("relationships must be a list")
    rel_ids = set()
    parent = {}
    children = {eid: [] for eid in by_id}
    for relation in relationships:
        rid = _valid_id(relation.get("id"), "relationship.id")
        if rid in rel_ids:
            raise SpecError(f"duplicate relationship id: {rid}")
        rel_ids.add(rid)
        rtype = relation.get("type")
        if rtype not in RELATION_TYPES:
            raise SpecError(f"relationship {rid} has unsupported type: {rtype}")
        source, target = relation.get("source"), relation.get("target")
        if source not in by_id or target not in by_id:
            raise SpecError(f"relationship {rid} has a missing endpoint")
        relation["unit"] = str(relation.get("unit", ""))
        relation["label"] = str(relation.get("label", ""))
        relation["relative_ratio"] = _ratio(relation.get("relative_ratio"), f"relationship {rid}.relative_ratio")
        relation["direction"] = relation.get("direction", "none" if rtype in {"contains", "parallel"} else "forward")
        if relation["direction"] not in DIRECTIONS:
            raise SpecError(f"relationship {rid} has invalid direction")
        relation["source_refs"] = list(relation.get("source_refs", []))
        if not relation["source_refs"]:
            raise SpecError(f"relationship {rid} has no source_refs")
        for ref in relation["source_refs"]:
            if str(ref).split("#", 1)[0] not in source_ids:
                raise SpecError(f"relationship {rid} has unknown source ref: {ref}")
        if rtype == "contains":
            if by_id[source]["kind"] not in {"group", "panel"}:
                raise SpecError(f"contains source {source} must be a group or panel")
            if by_id[target]["kind"] == "panel":
                raise SpecError("panels must be top-level objects")
            if target in parent:
                raise SpecError(f"object {target} has multiple containers")
            parent[target] = source
            children[source].append(target)
        else:
            if by_id[source]["kind"] != "entity" or by_id[target]["kind"] != "entity":
                raise SpecError(f"non-contains relationship {rid} must connect entity nodes")
            if source == target:
                raise SpecError(f"self-loop {rid} is not supported by the deterministic router")
    for values in children.values():
        values.sort()
    roots = sorted(eid for eid in by_id if eid not in parent)
    for eid in by_id:
        seen = set()
        current = eid
        while current in parent:
            if current in seen:
                raise SpecError(f"contains cycle involving {eid}")
            seen.add(current)
            current = parent[current]
    legend = list(spec.get("legend", []))
    legend_ids = set()
    mapped_types = set()
    for item in legend:
        lid = _valid_id(item.get("id"), "legend.id")
        if lid in legend_ids or item.get("relation_type") not in EDGE_TYPES:
            raise SpecError(f"invalid or duplicate legend item: {lid}")
        if item["relation_type"] in mapped_types:
            raise SpecError(f"duplicate legend relation_type: {item['relation_type']}")
        legend_ids.add(lid)
        mapped_types.add(item["relation_type"])
        item["label"] = str(item.get("label") or TYPE_LABELS[item["relation_type"]])
    used_types = sorted({r["type"] for r in relationships if r["type"] in EDGE_TYPES})
    for rtype in used_types:
        if rtype not in mapped_types:
            lid = f"legend_{rtype}"
            if lid in legend_ids:
                raise SpecError(f"generated legend id collides: {lid}")
            legend.append({"id": lid, "relation_type": rtype, "label": TYPE_LABELS[rtype]})
            legend_ids.add(lid)
    spec["legend"] = legend
    return spec


def apply_edits(spec: dict, edits: list) -> tuple[dict, list]:
    edited = copy.deepcopy(spec)
    entities = {e["id"]: e for e in edited["entities"]}
    relations = {r["id"]: r for r in edited.get("relationships", [])}
    log = []
    allowed_relation_fields = {"source", "target", "type", "direction", "label", "relative_ratio", "unit", "source_refs"}
    for index, edit in enumerate(edits or []):
        if not isinstance(edit, dict):
            raise SpecError(f"edit {index} must be an object")
        op = edit.get("op")
        if op == "set_label":
            target_kind, oid = edit.get("target_kind"), edit.get("id")
            if target_kind not in {"entity", "relationship"} or not isinstance(edit.get("value"), str):
                raise SpecError(f"invalid set_label edit {index}")
            collection = entities if target_kind == "entity" else relations
            if oid not in collection:
                raise SpecError(f"set_label target not found: {oid}")
            old = collection[oid].get("label", "")
            collection[oid]["label"] = edit["value"]
            log.append({"op": op, "target_kind": target_kind, "id": oid, "before": old, "after": edit["value"]})
        elif op == "set_relationship":
            rid = edit.get("id")
            changes = edit.get("set")
            if rid not in relations or not isinstance(changes, dict) or not changes:
                raise SpecError(f"invalid set_relationship edit {index}")
            unknown = set(changes) - allowed_relation_fields
            if unknown:
                raise SpecError(f"edit {index} has forbidden fields: {sorted(unknown)}")
            before = {key: copy.deepcopy(relations[rid].get(key)) for key in changes}
            for key, value in changes.items():
                relations[rid][key] = copy.deepcopy(value)
            log.append({"op": op, "id": rid, "before": before, "after": copy.deepcopy(changes)})
        else:
            raise SpecError(f"unsupported edit op at {index}: {op}")
    return validate_spec(edited), log


def text_width(text: str, size: float) -> float:
    units = 0.0
    for char in text:
        if char == "\t":
            units += 2.0
        elif unicodedata.east_asian_width(char) in {"W", "F"}:
            units += 1.0
        else:
            units += 0.56
    return units * size


def wrap_text(text: str, max_width: float, size: float) -> list[str]:
    lines = []
    for paragraph in str(text).splitlines() or [""]:
        tokens = re.findall(r"[A-Za-z0-9_./%+\-]+|\s+|.", paragraph, flags=re.S)
        current = ""
        for token in tokens:
            candidate = current + token
            if current and text_width(candidate.rstrip(), size) > max_width:
                lines.append(current.rstrip())
                current = token.lstrip()
            else:
                current = candidate
            while text_width(current, size) > max_width and len(current) > 1:
                cut = len(current) - 1
                while cut > 1 and text_width(current[:cut], size) > max_width:
                    cut -= 1
                lines.append(current[:cut])
                current = current[cut:]
        lines.append(current.rstrip())
    return lines or [""]


def entity_required_size(entity: dict, fixed_width: float | None = None) -> tuple[float, float]:
    font_size = 16.0
    if fixed_width is None:
        full_width = max(text_width(line, font_size) for line in entity["label"].splitlines())
        width = max(160.0, min(260.0, full_width + 32.0))
    else:
        width = fixed_width
    lines = wrap_text(entity["label"], width - 28.0, font_size)
    height = max(68.0, 20.0 + 22.0 * len(lines) + (38.0 if entity.get("relative_ratio") is not None else 0.0))
    return width, height


def containment_signature(spec: dict) -> list[tuple[str, str, str]]:
    return sorted((r["id"], r["source"], r["target"]) for r in spec.get("relationships", []) if r["type"] == "contains")


def make_layout(spec: dict, base: dict | None = None) -> dict:
    if base and set(base.get("nodes", {})) == {e["id"] for e in spec["entities"] if e["kind"] == "entity"}:
        return reuse_layout(spec, base)
    entities = {e["id"]: e for e in spec["entities"]}
    children = {eid: [] for eid in entities}
    parent = {}
    for relation in spec.get("relationships", []):
        if relation["type"] == "contains":
            children[relation["source"]].append(relation["target"])
            parent[relation["target"]] = relation["source"]
    for values in children.values():
        values.sort()
    roots = sorted(eid for eid in entities if eid not in parent)
    relations = [r for r in spec.get("relationships", []) if r["type"] in EDGE_TYPES]

    def branch_of(eid: str, container: str | None):
        current = eid
        seen = set()
        while current in parent and parent[current] != container:
            current = parent[current]
            if current in seen:
                return None
            seen.add(current)
        if container is None:
            return current if current not in parent else None
        return current if parent.get(current) == container else None

    def ranks_for(container: str | None, branch_ids: list[str]) -> dict[str, int]:
        adjacency = {bid: set() for bid in branch_ids}
        indegree = {bid: 0 for bid in branch_ids}
        for relation in relations:
            if relation["direction"] == "none":
                continue
            left, right = branch_of(relation["source"], container), branch_of(relation["target"], container)
            if left in adjacency and right in adjacency and left != right and right not in adjacency[left]:
                adjacency[left].add(right)
                indegree[right] += 1
        ready = sorted(bid for bid in branch_ids if indegree[bid] == 0)
        ranks = {bid: 0 for bid in ready}
        order = []
        while ready:
            current = ready.pop(0)
            order.append(current)
            for nxt in sorted(adjacency[current]):
                indegree[nxt] -= 1
                ranks[nxt] = max(ranks.get(nxt, 0), ranks[current] + 1)
                if indegree[nxt] == 0:
                    ready.append(nxt)
                    ready.sort()
        leftover = sorted(set(branch_ids) - set(order))
        next_rank = max(ranks.values(), default=-1) + 1
        for bid in leftover:
            ranks[bid] = next_rank
        return ranks

    def layout_block(eid: str) -> dict:
        entity = entities[eid]
        if entity["kind"] == "entity":
            width, height = entity_required_size(entity)
            return {"w": width, "h": height, "nodes": {eid: {"x": 0.0, "y": 0.0, "w": width, "h": height}}, "groups": {}}
        child_blocks = {cid: layout_block(cid) for cid in children[eid]}
        if not child_blocks:
            child_blocks = {}
        content_w, content_h, placements = arrange_container(eid, child_blocks)
        width, height = content_w + 40.0, content_h + 66.0
        title_prefix = f"({entity['panel_label']}) " if entity["kind"] == "panel" else ""
        width = max(width, text_width(title_prefix + entity["label"], 16.0) + 28.0)
        nodes, groups = {}, {eid: {"x": 0.0, "y": 0.0, "w": width, "h": height}}
        for cid, (x, y) in placements.items():
            block = child_blocks[cid]
            dx, dy = x + 20.0, y + 46.0
            for nid, box in block["nodes"].items():
                nodes[nid] = {**box, "x": box["x"] + dx, "y": box["y"] + dy}
            for gid, box in block["groups"].items():
                groups[gid] = {**box, "x": box["x"] + dx, "y": box["y"] + dy}
        return {"w": width, "h": height, "nodes": nodes, "groups": groups}

    def arrange_root(blocks):
        ids = sorted(blocks)
        if not ids:
            return 160.0, 40.0, {}
        # Reuse the same ranking logic with a compact local implementation.
        ranks = ranks_for(None, ids)
        ordered = sorted(ids, key=lambda bid: (ranks[bid], bid))
        gap_main, gap_cross = 70.0, 28.0
        levels = sorted(set(ranks.values()))
        sizes = {level: [blocks[bid] for bid in ordered if ranks[bid] == level] for level in levels}
        if spec["orientation"] == "LR":
            widths = {level: max(b["w"] for b in sizes[level]) for level in levels}
            heights = {level: sum(b["h"] for b in sizes[level]) + gap_cross * (len(sizes[level]) - 1) for level in levels}
            width = sum(widths.values()) + gap_main * (len(levels) - 1)
            height = max(heights.values())
            x, placements = 0.0, {}
            for level in levels:
                y = (height - heights[level]) / 2.0
                for bid in [v for v in ordered if ranks[v] == level]:
                    block = blocks[bid]
                    placements[bid] = (x + (widths[level] - block["w"]) / 2.0, y)
                    y += block["h"] + gap_cross
                x += widths[level] + gap_main
            return width, height, placements
        heights = {level: max(b["h"] for b in sizes[level]) for level in levels}
        widths = {level: sum(b["w"] for b in sizes[level]) + gap_cross * (len(sizes[level]) - 1) for level in levels}
        height = sum(heights.values()) + gap_main * (len(levels) - 1)
        width = max(widths.values())
        y, placements = 0.0, {}
        for level in levels:
            x = (width - widths[level]) / 2.0
            for bid in [v for v in ordered if ranks[v] == level]:
                block = blocks[bid]
                placements[bid] = (x, y + (heights[level] - block["h"]) / 2.0)
                x += block["w"] + gap_cross
            y += heights[level] + gap_main
        return width, height, placements

    def arrange_container(container, blocks):
        ids = sorted(blocks)
        if not ids:
            return 160.0, 40.0, {}
        ranks = ranks_for(container, ids)
        levels = sorted(set(ranks.values()))
        gap_main, gap_cross = 70.0, 24.0
        if spec["orientation"] == "LR":
            widths = {v: max(blocks[b]["w"] for b in ids if ranks[b] == v) for v in levels}
            heights = {v: sum(blocks[b]["h"] for b in ids if ranks[b] == v) + gap_cross * (len([b for b in ids if ranks[b] == v]) - 1) for v in levels}
            w, h = sum(widths.values()) + gap_main * (len(levels) - 1), max(heights.values())
            x, result = 0.0, {}
            for v in levels:
                y = (h - heights[v]) / 2.0
                for b in [b for b in ids if ranks[b] == v]:
                    result[b] = (x + (widths[v] - blocks[b]["w"]) / 2.0, y)
                    y += blocks[b]["h"] + gap_cross
                x += widths[v] + gap_main
            return w, h, result
        heights = {v: max(blocks[b]["h"] for b in ids if ranks[b] == v) for v in levels}
        widths = {v: sum(blocks[b]["w"] for b in ids if ranks[b] == v) + gap_cross * (len([b for b in ids if ranks[b] == v]) - 1) for v in levels}
        w, h = max(widths.values()), sum(heights.values()) + gap_main * (len(levels) - 1)
        y, result = 0.0, {}
        for v in levels:
            x = (w - widths[v]) / 2.0
            for b in [b for b in ids if ranks[b] == v]:
                result[b] = (x, y + (heights[v] - blocks[b]["h"]) / 2.0)
                x += blocks[b]["w"] + gap_cross
            y += heights[v] + gap_main
        return w, h, result

    root_blocks = {rid: layout_block(rid) for rid in roots}
    root_w, root_h, root_positions = arrange_root(root_blocks)
    nodes, groups = {}, {}
    for rid, (x, y) in root_positions.items():
        dx, dy = x + 40.0, y + 60.0
        block = root_blocks[rid]
        for nid, box in block["nodes"].items():
            nodes[nid] = {**box, "x": box["x"] + dx, "y": box["y"] + dy}
        for gid, box in block["groups"].items():
            groups[gid] = {**box, "x": box["x"] + dx, "y": box["y"] + dy}
    legend_rows = max(1, math.ceil(len(spec["legend"]) / 3))
    width = max(640.0, root_w + 80.0)
    height = max(360.0, root_h + 130.0 + legend_rows * 30.0)
    layout = {"canvas": {"width": width, "height": height}, "orientation": spec["orientation"], "nodes": nodes, "groups": groups, "geometry_policy": "automatic_layered"}
    layout["edges"] = route_edges(spec, layout)
    return layout


def reuse_layout(spec: dict, base: dict) -> dict:
    layout = copy.deepcopy(base)
    layout["geometry_policy"] = "preserve_unmodified_geometry"
    entities = {e["id"]: e for e in spec["entities"] if e["kind"] == "entity"}
    group_entities = {e["id"]: e for e in spec["entities"] if e["kind"] in {"group", "panel"}}
    for eid, entity in entities.items():
        box = layout["nodes"][eid]
        _, required_h = entity_required_size(entity, box["w"])
        box["h"] = max(box["h"], required_h)
    children = {e["id"]: [] for e in spec["entities"] if e["kind"] in {"group", "panel"}}
    for relation in spec.get("relationships", []):
        if relation["type"] == "contains":
            children[relation["source"]].append(relation["target"])

    def expand_group(gid):
        for cid in children.get(gid, []):
            if cid in layout["groups"]:
                expand_group(cid)
        if gid not in layout["groups"]:
            return
        boxes = [layout["nodes"].get(cid) or layout["groups"].get(cid) for cid in children.get(gid, [])]
        boxes = [box for box in boxes if box]
        group = layout["groups"][gid]
        entity = group_entities[gid]
        prefix = f"({entity['panel_label']}) " if entity["kind"] == "panel" else ""
        group["w"] = max(group["w"], text_width(prefix + entity["label"], 16.0) + 28.0)
        if not boxes:
            return
        left = min(group["x"], min(b["x"] for b in boxes) - 20.0)
        top = min(group["y"], min(b["y"] for b in boxes) - 46.0)
        right = max(group["x"] + group["w"], max(b["x"] + b["w"] for b in boxes) + 20.0)
        bottom = max(group["y"] + group["h"], max(b["y"] + b["h"] for b in boxes) + 20.0)
        group.update({"x": left, "y": top, "w": right - left, "h": bottom - top})

    for gid in sorted(layout["groups"], reverse=True):
        expand_group(gid)
    max_right = max([b["x"] + b["w"] for b in layout["nodes"].values()] + [b["x"] + b["w"] for b in layout["groups"].values()] + [600.0])
    max_bottom = max([b["y"] + b["h"] for b in layout["nodes"].values()] + [b["y"] + b["h"] for b in layout["groups"].values()] + [300.0])
    layout["canvas"]["width"] = max(layout["canvas"]["width"], max_right + 40.0)
    layout["canvas"]["height"] = max(layout["canvas"]["height"], max_bottom + 110.0)
    layout["edges"] = route_edges(spec, layout)
    return layout


def route_edges(spec: dict, layout: dict) -> dict:
    routes = {}
    relations = sorted((r for r in spec.get("relationships", []) if r["type"] in EDGE_TYPES), key=lambda r: r["id"])
    occupied_label_boxes = []
    for index, relation in enumerate(relations):
        visual_source, visual_target = relation["source"], relation["target"]
        if relation["direction"] == "reverse":
            visual_source, visual_target = visual_target, visual_source
        source = layout["nodes"][visual_source]
        target = layout["nodes"][visual_target]
        offset = (index % 5) * 9.0
        points = []
        if layout["orientation"] == "LR":
            if target["x"] >= source["x"] + source["w"] + 16.0:
                start = (source["x"] + source["w"], source["y"] + source["h"] / 2.0)
                end = (target["x"], target["y"] + target["h"] / 2.0)
                mid = (start[0] + end[0]) / 2.0 + offset
                points = [start, (mid, start[1]), (mid, end[1]), end]
            elif source["x"] >= target["x"] + target["w"] + 16.0:
                start = (source["x"], source["y"] + source["h"] / 2.0)
                end = (target["x"] + target["w"], target["y"] + target["h"] / 2.0)
                mid = (start[0] + end[0]) / 2.0 - offset
                points = [start, (mid, start[1]), (mid, end[1]), end]
            else:
                lane = max(source["x"] + source["w"], target["x"] + target["w"]) + 24.0 + offset
                start = (source["x"] + source["w"], source["y"] + source["h"] / 2.0)
                end = (target["x"] + target["w"], target["y"] + target["h"] / 2.0)
                points = [start, (lane, start[1]), (lane, end[1]), end]
        else:
            if target["y"] >= source["y"] + source["h"] + 16.0:
                start = (source["x"] + source["w"] / 2.0, source["y"] + source["h"])
                end = (target["x"] + target["w"] / 2.0, target["y"])
                mid = (start[1] + end[1]) / 2.0 + offset
                points = [start, (start[0], mid), (end[0], mid), end]
            elif source["y"] >= target["y"] + target["h"] + 16.0:
                start = (source["x"] + source["w"] / 2.0, source["y"])
                end = (target["x"] + target["w"] / 2.0, target["y"] + target["h"])
                mid = (start[1] + end[1]) / 2.0 - offset
                points = [start, (start[0], mid), (end[0], mid), end]
            else:
                lane = max(source["y"] + source["h"], target["y"] + target["h"]) + 24.0 + offset
                start = (source["x"] + source["w"] / 2.0, source["y"] + source["h"])
                end = (target["x"] + target["w"] / 2.0, target["y"] + target["h"])
                points = [start, (start[0], lane), (end[0], lane), end]
        clean = [points[0]]
        for point in points[1:]:
            if point != clean[-1]:
                clean.append(point)
        label_lines = wrap_text(relation.get("label", ""), 190.0, 13.0) if relation.get("label") else []
        label_w = max([text_width(line, 13.0) for line in label_lines] + [0.0]) + 10.0
        label_h = len(label_lines) * 17.0 + 6.0
        candidates = []
        segments = sorted(zip(clean, clean[1:]), key=lambda pair: math.dist(pair[0], pair[1]), reverse=True)
        for segment_rank, (start, end) in enumerate(segments):
            mid_x, mid_y = (start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0
            dx, dy = end[0] - start[0], end[1] - start[1]
            length = math.hypot(dx, dy)
            normal_x, normal_y = (-dy / length, dx / length) if length else (0.0, 0.0)
            clearance = abs(normal_x) * label_w / 2.0 + abs(normal_y) * label_h / 2.0 + 8.0
            for offset_index, signed_clearance in enumerate((0.0, clearance, -clearance)):
                cx = mid_x + normal_x * signed_clearance
                cy = mid_y + normal_y * signed_clearance
                box = {"x": cx - label_w / 2.0, "y": cy - label_h / 2.0, "w": label_w, "h": label_h}
                collision = sum(_intersection(box, other) for other in occupied_label_boxes)
                collision += sum(_intersection(box, node) for node in layout["nodes"].values())
                outside = 0.0 if _inside(box, layout["canvas"]) else 1.0
                candidates.append((outside * 1e9 + collision * 1e3 + segment_rank + offset_index * 0.5, cx, cy, box))
        _, label_x, label_y, label_box = min(candidates, key=lambda item: item[0])
        if label_lines:
            occupied_label_boxes.append(label_box)
        routes[relation["id"]] = {
            "points": [[round(x, 3), round(y, 3)] for x, y in clean],
            "visual_source": visual_source,
            "visual_target": visual_target,
            "marker_start": relation["direction"] == "both",
            "marker_end": relation["direction"] in {"forward", "reverse", "both"},
            "label_box": label_box,
            "label_lines": label_lines,
            "label_center": [label_x, label_y],
        }
    return routes


def svg_tag(tag: str) -> str:
    return f"{{{SVG_NS}}}{tag}"


def add_text(parent, x, y, text, *, size=16, fill="#0F172A", anchor="start", weight="400", oid=None):
    attrs = {"x": f"{x:.2f}", "y": f"{y:.2f}", "font-size": str(size), "font-family": FONT_FAMILY, "fill": fill, "text-anchor": anchor, "font-weight": weight}
    if oid:
        attrs["id"] = oid
    node = ET.SubElement(parent, svg_tag("text"), attrs)
    node.text = text
    return node


def render_svg(spec: dict, layout: dict, path: str | Path) -> None:
    ET.register_namespace("", SVG_NS)
    ET.register_namespace("inkscape", "http://www.inkscape.org/namespaces/inkscape")
    width, height = layout["canvas"]["width"], layout["canvas"]["height"]
    root = ET.Element(svg_tag("svg"), {"width": f"{width:.0f}", "height": f"{height:.0f}", "viewBox": f"0 0 {width:.3f} {height:.3f}", "role": "img", "aria-labelledby": "svg-title svg-desc"})
    ET.SubElement(root, svg_tag("title"), {"id": "svg-title"}).text = spec["title"]
    ET.SubElement(root, svg_tag("desc"), {"id": "svg-desc"}).text = "Layered editable relationship schematic; stable IDs connect source tables, entities, relationships and legend entries."
    defs = ET.SubElement(root, svg_tag("defs"), {"id": "defs"})
    for rtype, color in TYPE_COLORS.items():
        marker = ET.SubElement(defs, svg_tag("marker"), {"id": f"arrow-{rtype}", "viewBox": "0 0 10 10", "refX": "9", "refY": "5", "markerWidth": "7", "markerHeight": "7", "orient": "auto-start-reverse", "markerUnits": "strokeWidth"})
        ET.SubElement(marker, svg_tag("path"), {"d": "M 0 0 L 10 5 L 0 10 z", "fill": color})
    background = ET.SubElement(root, svg_tag("g"), {"id": "layer-background", f"{{{INKSCAPE_NS}}}groupmode": "layer"})
    ET.SubElement(background, svg_tag("rect"), {"id": "canvas-background", "x": "0", "y": "0", "width": f"{width:.2f}", "height": f"{height:.2f}", "fill": "#FFFFFF"})
    add_text(background, 40, 34, spec["title"], size=22, weight="600", oid="figure-title")
    group_layer = ET.SubElement(root, svg_tag("g"), {"id": "layer-groups", f"{{{INKSCAPE_NS}}}groupmode": "layer"})
    entities = {e["id"]: e for e in spec["entities"]}
    for gid in sorted(layout["groups"], key=lambda v: (layout["groups"][v]["x"], layout["groups"][v]["y"], v)):
        box, entity = layout["groups"][gid], entities[gid]
        is_panel = entity["kind"] == "panel"
        group = ET.SubElement(group_layer, svg_tag("g"), {"id": f"group:{gid}", "data-entity-id": gid, "data-kind": entity["kind"]})
        ET.SubElement(group, svg_tag("rect"), {"id": f"group-box:{gid}", "x": f"{box['x']:.2f}", "y": f"{box['y']:.2f}", "width": f"{box['w']:.2f}", "height": f"{box['h']:.2f}", "rx": "12", "fill": "#F8FAFC" if is_panel else "#F1F5F9", "stroke": "#64748B" if is_panel else "#94A3B8", "stroke-width": "1.4", "stroke-dasharray": "none" if is_panel else "6 4"})
        prefix = f"({entity['panel_label']}) " if is_panel else ""
        add_text(group, box["x"] + 14, box["y"] + 27, prefix + entity["label"], size=16, weight="600", oid=f"panel-label:{gid}" if is_panel else f"group-label:{gid}")
    edge_layer = ET.SubElement(root, svg_tag("g"), {"id": "layer-edges", f"{{{INKSCAPE_NS}}}groupmode": "layer"})
    legend_map = {item["relation_type"]: item["id"] for item in spec["legend"]}
    for relation in sorted((r for r in spec.get("relationships", []) if r["type"] in EDGE_TYPES), key=lambda r: r["id"]):
        route = layout["edges"][relation["id"]]
        color = TYPE_COLORS[relation["type"]]
        group = ET.SubElement(edge_layer, svg_tag("g"), {"id": f"edge:{relation['id']}", "data-relation-id": relation["id"], "data-source": relation["source"], "data-target": relation["target"], "data-relation-type": relation["type"], "data-direction": relation["direction"], "data-legend-id": legend_map[relation["type"]], "data-source-refs": "|".join(relation["source_refs"])})
        points = " ".join(f"{x:.2f},{y:.2f}" for x, y in route["points"])
        attrs = {"id": f"edge-path:{relation['id']}", "points": points, "fill": "none", "stroke": color, "stroke-width": "2.2", "stroke-linejoin": "round", "stroke-linecap": "round"}
        if relation["type"] == "parallel":
            attrs["stroke-dasharray"] = "7 5"
        if route["marker_end"]:
            attrs["marker-end"] = f"url(#arrow-{relation['type']})"
        if route["marker_start"]:
            attrs["marker-start"] = f"url(#arrow-{relation['type']})"
        ET.SubElement(group, svg_tag("polyline"), attrs)
        if route["label_lines"]:
            box = route["label_box"]
            ET.SubElement(group, svg_tag("rect"), {"id": f"edge-label-bg:{relation['id']}", "x": f"{box['x']:.2f}", "y": f"{box['y']:.2f}", "width": f"{box['w']:.2f}", "height": f"{box['h']:.2f}", "rx": "4", "fill": "#FFFFFF", "fill-opacity": "0.94"})
            start_y = route["label_center"][1] - (len(route["label_lines"]) - 1) * 8.5 + 4.5
            for line_index, line in enumerate(route["label_lines"]):
                add_text(group, route["label_center"][0], start_y + line_index * 17.0, line, size=13, fill=color, anchor="middle", oid=f"edge-label:{relation['id']}:{line_index}")
    node_layer = ET.SubElement(root, svg_tag("g"), {"id": "layer-nodes", f"{{{INKSCAPE_NS}}}groupmode": "layer"})
    ratio_max = {}
    for entity in spec["entities"]:
        if entity["kind"] == "entity" and entity.get("relative_ratio") is not None:
            key = entity.get("unit", "")
            ratio_max[key] = max(ratio_max.get(key, 0.0), entity["relative_ratio"])
    for eid in sorted(layout["nodes"]):
        entity, box = entities[eid], layout["nodes"][eid]
        group = ET.SubElement(node_layer, svg_tag("g"), {"id": f"node:{eid}", "data-entity-id": eid, "data-source-refs": "|".join(entity["source_refs"]), "data-relative-ratio": "" if entity.get("relative_ratio") is None else str(entity["relative_ratio"]), "data-unit": entity.get("unit", "")})
        ET.SubElement(group, svg_tag("desc")).text = "Sources: " + "; ".join(entity["source_refs"])
        ET.SubElement(group, svg_tag("rect"), {"id": f"node-box:{eid}", "x": f"{box['x']:.2f}", "y": f"{box['y']:.2f}", "width": f"{box['w']:.2f}", "height": f"{box['h']:.2f}", "rx": "10", "fill": "#FFFFFF", "stroke": "#334155", "stroke-width": "1.5"})
        lines = wrap_text(entity["label"], box["w"] - 28.0, 16.0)
        baseline = box["y"] + 25.0
        for line_index, line in enumerate(lines):
            add_text(group, box["x"] + 14.0, baseline + 22.0 * line_index, line, size=16, oid=f"node-label:{eid}:{line_index}")
        if entity.get("relative_ratio") is not None:
            label = f"ratio={entity['relative_ratio']:g}" + (f" {entity['unit']}" if entity.get("unit") else "")
            add_text(group, box["x"] + 14.0, baseline + 22.0 * len(lines), label, size=13, fill="#475569", oid=f"node-ratio-label:{eid}")
            inner = box["w"] - 28.0
            bar_w = inner * entity["relative_ratio"] / ratio_max[entity.get("unit", "")]
            ET.SubElement(group, svg_tag("rect"), {"id": f"node-ratio-track:{eid}", "x": f"{box['x'] + 14:.2f}", "y": f"{box['y'] + box['h'] - 16:.2f}", "width": f"{inner:.2f}", "height": "6", "rx": "3", "fill": "#E2E8F0"})
            ET.SubElement(group, svg_tag("rect"), {"id": f"node-ratio-bar:{eid}", "x": f"{box['x'] + 14:.2f}", "y": f"{box['y'] + box['h'] - 16:.2f}", "width": f"{bar_w:.3f}", "height": "6", "rx": "3", "fill": "#3B82F6", "data-ratio-scale": f"unit={entity.get('unit', '')};max={ratio_max[entity.get('unit', '')]:g}"})
    legend_layer = ET.SubElement(root, svg_tag("g"), {"id": "layer-legend", f"{{{INKSCAPE_NS}}}groupmode": "layer"})
    entries = spec["legend"]
    columns = max(1, min(3, int((width - 80.0) // 210.0)))
    rows = max(1, math.ceil(len(entries) / columns))
    legend_y = height - rows * 30.0 - 34.0
    add_text(legend_layer, 40, legend_y - 10, "图例 / Legend", size=13, weight="600", fill="#475569", oid="legend-title")
    for index, item in enumerate(entries):
        row, column = divmod(index, columns)
        x, y = 40.0 + column * ((width - 80.0) / columns), legend_y + row * 30.0 + 10.0
        rtype = item["relation_type"]
        entry = ET.SubElement(legend_layer, svg_tag("g"), {"id": f"legend-entry:{item['id']}", "data-legend-id": item["id"], "data-relation-type": rtype})
        attrs = {"x1": f"{x:.2f}", "y1": f"{y:.2f}", "x2": f"{x + 42:.2f}", "y2": f"{y:.2f}", "stroke": TYPE_COLORS[rtype], "stroke-width": "2.2"}
        if rtype == "parallel":
            attrs["stroke-dasharray"] = "7 5"
        else:
            attrs["marker-end"] = f"url(#arrow-{rtype})"
        ET.SubElement(entry, svg_tag("line"), attrs)
        add_text(entry, x + 52, y + 4.5, item["label"], size=13, fill="#334155", oid=f"legend-label:{item['id']}")
    tree = ET.ElementTree(root)
    ET.indent(tree, space="  ")
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tree.write(target, encoding="utf-8", xml_declaration=True)


def write_tables(spec: dict, output: Path) -> None:
    table_dir = output / "tables"
    table_dir.mkdir(parents=True, exist_ok=True)
    entity_fields = ["id", "kind", "label", "panel_label", "relative_ratio", "unit", "source_refs", "note"]
    with (table_dir / "entities.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=entity_fields)
        writer.writeheader()
        for entity in spec["entities"]:
            writer.writerow({key: "|".join(entity.get(key, [])) if key == "source_refs" else entity.get(key, "") for key in entity_fields})
    relation_fields = ["id", "type", "source", "target", "direction", "label", "relative_ratio", "unit", "source_refs", "note"]
    with (table_dir / "relationships.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=relation_fields)
        writer.writeheader()
        for relation in spec.get("relationships", []):
            writer.writerow({key: "|".join(relation.get(key, [])) if key == "source_refs" else relation.get(key, "") for key in relation_fields})
    source_fields = ["id", "type", "path", "description"]
    with (table_dir / "sources.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=source_fields)
        writer.writeheader()
        for source in spec["sources"]:
            writer.writerow({key: source.get(key, "") for key in source_fields})


def _inside(box, canvas) -> bool:
    return box["x"] >= -0.01 and box["y"] >= -0.01 and box["x"] + box["w"] <= canvas["width"] + 0.01 and box["y"] + box["h"] <= canvas["height"] + 0.01


def _intersection(a, b):
    left = a["x"] if a["x"] >= b["x"] else b["x"]
    top = a["y"] if a["y"] >= b["y"] else b["y"]
    a_right, b_right = a["x"] + a["w"], b["x"] + b["w"]
    a_bottom, b_bottom = a["y"] + a["h"], b["y"] + b["h"]
    right = a_right if a_right <= b_right else b_right
    bottom = a_bottom if a_bottom <= b_bottom else b_bottom
    width = right - left if right > left else 0.0
    height = bottom - top if bottom > top else 0.0
    return width * height


def _orientation(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _proper_cross(a, b, c, d) -> bool:
    return _orientation(a, b, c) * _orientation(a, b, d) < -1e-7 and _orientation(c, d, a) * _orientation(c, d, b) < -1e-7


def _segment_hits_box(a, b, box) -> bool:
    if box["x"] < a[0] < box["x"] + box["w"] and box["y"] < a[1] < box["y"] + box["h"]:
        return True
    if box["x"] < b[0] < box["x"] + box["w"] and box["y"] < b[1] < box["y"] + box["h"]:
        return True
    corners = [(box["x"], box["y"]), (box["x"] + box["w"], box["y"]), (box["x"] + box["w"], box["y"] + box["h"]), (box["x"], box["y"] + box["h"])]
    return any(_proper_cross(a, b, corners[i], corners[(i + 1) % 4]) for i in range(4))


def validate_layout(spec: dict, layout: dict, svg_path: Path) -> dict:
    errors, warnings = [], []
    entities = {e["id"]: e for e in spec["entities"]}
    relations = {r["id"]: r for r in spec.get("relationships", []) if r["type"] in EDGE_TYPES}
    canvas = layout["canvas"]
    for kind in ("nodes", "groups"):
        for oid, box in layout[kind].items():
            if not _inside(box, canvas):
                errors.append({"code": "out_of_bounds", "objects": [oid]})
    for eid, box in layout["nodes"].items():
        _, required_h = entity_required_size(entities[eid], box["w"])
        if required_h > box["h"] + 0.01:
            errors.append({"code": "label_overflow", "objects": [eid], "required_height": required_h, "actual_height": box["h"]})
    for gid, box in layout["groups"].items():
        entity = entities[gid]
        prefix = f"({entity['panel_label']}) " if entity["kind"] == "panel" else ""
        required_w = text_width(prefix + entity["label"], 16.0) + 28.0
        if required_w > box["w"] + 0.01:
            errors.append({"code": "group_label_overflow", "objects": [gid], "required_width": required_w, "actual_width": box["w"]})
    node_items = sorted(layout["nodes"].items())
    for index, (left_id, left) in enumerate(node_items):
        for right_id, right in node_items[index + 1:]:
            if _intersection(left, right) > 1.0:
                errors.append({"code": "node_overlap", "objects": [left_id, right_id]})
    parent = {r["target"]: r["source"] for r in spec.get("relationships", []) if r["type"] == "contains"}
    for child, group_id in parent.items():
        box = layout["nodes"].get(child) or layout["groups"].get(child)
        group = layout["groups"].get(group_id)
        if box and group and (box["x"] < group["x"] or box["y"] < group["y"] or box["x"] + box["w"] > group["x"] + group["w"] + 0.01 or box["y"] + box["h"] > group["y"] + group["h"] + 0.01):
            errors.append({"code": "group_escape", "objects": [child, group_id]})
    segments = []
    edge_labels = []
    for rid, route in layout["edges"].items():
        relation = relations[rid]
        expected_start = relation["direction"] == "both"
        expected_end = relation["direction"] in {"forward", "reverse", "both"}
        if route["marker_start"] != expected_start or route["marker_end"] != expected_end:
            errors.append({"code": "reverse_or_missing_arrow", "objects": [rid]})
        if not _inside(route["label_box"], canvas):
            errors.append({"code": "edge_label_out_of_bounds", "objects": [rid]})
        if route["label_lines"]:
            for nid, box in node_items:
                if _intersection(route["label_box"], box) > 1.0:
                    errors.append({"code": "edge_label_overlaps_node", "objects": [rid, nid]})
            for other_id, other_box in edge_labels:
                if _intersection(route["label_box"], other_box) > 1.0:
                    errors.append({"code": "edge_label_overlap", "objects": [rid, other_id]})
            edge_labels.append((rid, route["label_box"]))
        for point in route["points"]:
            if point[0] < 0 or point[1] < 0 or point[0] > canvas["width"] or point[1] > canvas["height"]:
                errors.append({"code": "edge_out_of_bounds", "objects": [rid]})
                break
        for a, b in zip(route["points"], route["points"][1:]):
            segments.append((rid, a, b))
            for nid, box in node_items:
                if nid not in {relation["source"], relation["target"]} and _segment_hits_box(a, b, box):
                    errors.append({"code": "edge_crosses_node", "objects": [rid, nid]})
    for index, (left_id, a, b) in enumerate(segments):
        for right_id, c, d in segments[index + 1:]:
            if left_id != right_id and _proper_cross(a, b, c, d):
                warnings.append({"code": "edge_crossing", "objects": [left_id, right_id]})
    scale = min(1.0, 600.0 / canvas["width"])
    effective_min_font = 13.0 * scale
    if effective_min_font < 7.0:
        warnings.append({"code": "small_preview_text", "effective_min_font_px": round(effective_min_font, 2), "thumbnail_width_px": 600})
    try:
        tree = ET.parse(svg_path)
        ids = [node.attrib["id"] for node in tree.iter() if "id" in node.attrib]
        if len(ids) != len(set(ids)):
            errors.append({"code": "duplicate_svg_ids"})
        required_layers = {"layer-background", "layer-groups", "layer-edges", "layer-nodes", "layer-legend"}
        if not required_layers.issubset(ids):
            errors.append({"code": "missing_svg_layers", "missing": sorted(required_layers - set(ids))})
    except (ET.ParseError, OSError) as exc:
        errors.append({"code": "invalid_svg", "message": str(exc)})
    return {"status": "failed" if errors else ("passed_with_warnings" if warnings else "passed"), "errors": errors, "warnings": warnings, "metrics": {"entities": len(layout["nodes"]), "groups": len(layout["groups"]), "directed_or_undirected_edges": len(layout["edges"]), "canvas_width": canvas["width"], "canvas_height": canvas["height"], "thumbnail_min_font_px": round(effective_min_font, 2)}}


def export_files(svg_path: Path, output: Path) -> dict:
    import cairosvg

    png_path, pdf_path = output / "schematic.png", output / "schematic.pdf"
    tree = ET.parse(svg_path).getroot()
    width = float(tree.attrib["width"])
    height = float(tree.attrib["height"])
    pixel_width = int(math.ceil(width * 2.0))
    pixel_height = int(math.ceil(height * 2.0))
    cairosvg.svg2png(url=str(svg_path), write_to=str(png_path), output_width=pixel_width, output_height=pixel_height, unsafe=False)
    cairosvg.svg2pdf(url=str(svg_path), write_to=str(pdf_path), unsafe=False)
    png_bytes = png_path.read_bytes()
    pdf_bytes = pdf_path.read_bytes()
    if png_bytes[:8] != b"\x89PNG\r\n\x1a\n":
        raise RuntimeError("PNG signature check failed")
    actual_width, actual_height = struct.unpack(">II", png_bytes[16:24])
    if (actual_width, actual_height) != (pixel_width, pixel_height):
        raise RuntimeError("PNG IHDR dimensions differ from requested export")
    if not pdf_bytes.startswith(b"%PDF-") or b"%%EOF" not in pdf_bytes[-1024:]:
        raise RuntimeError("PDF header/EOF check failed")
    return {"status": "passed", "renderer": "CairoSVG", "renderer_version": cairosvg.__version__, "font_family": FONT_FAMILY, "png": {"width": actual_width, "height": actual_height, "scale": 2.0, "sha256": sha256(png_path)}, "pdf": {"header": pdf_bytes[:8].decode("ascii", errors="replace"), "sha256": sha256(pdf_path)}, "svg_sha256": sha256(svg_path)}


def compare_versions(original: dict, edited: dict, before_layout: dict, after_layout: dict, edit_log: list) -> dict:
    def edge_map(spec):
        return {r["id"]: {key: r.get(key) for key in ("type", "source", "target", "direction", "label", "relative_ratio", "unit", "source_refs")} for r in spec.get("relationships", [])}
    before, after = edge_map(original), edge_map(edited)
    added = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    modified = sorted(rid for rid in set(before) & set(after) if before[rid] != after[rid])
    reversed_edges = []
    for rid in sorted(set(before) & set(after)):
        old, new = before[rid], after[rid]
        old_pair = (old["source"], old["target"]) if old["direction"] == "forward" else ((old["target"], old["source"]) if old["direction"] == "reverse" else None)
        new_pair = (new["source"], new["target"]) if new["direction"] == "forward" else ((new["target"], new["source"]) if new["direction"] == "reverse" else None)
        if old_pair and new_pair and old_pair == (new_pair[1], new_pair[0]) and old_pair[0] != old_pair[1]:
            reversed_edges.append(rid)
    changed_entity_ids = {entry["id"] for entry in edit_log if entry.get("target_kind") == "entity"}
    unintended_moves = []
    for nid in sorted(set(before_layout["nodes"]) & set(after_layout["nodes"])):
        if nid not in changed_entity_ids and before_layout["nodes"][nid] != after_layout["nodes"][nid]:
            unintended_moves.append(nid)
    original_entities = {e["id"]: e for e in original["entities"]}
    edited_entities = {e["id"]: e for e in edited["entities"]}
    parent = {r["target"]: r["source"] for r in original.get("relationships", []) if r["type"] == "contains"}
    allowed_group_changes = {gid for gid in changed_entity_ids if gid in before_layout["groups"]}
    for eid in changed_entity_ids:
        current = parent.get(eid)
        while current:
            allowed_group_changes.add(current)
            current = parent.get(current)
    unintended_group_moves = [gid for gid in sorted(set(before_layout["groups"]) & set(after_layout["groups"])) if gid not in allowed_group_changes and before_layout["groups"][gid] != after_layout["groups"][gid]]
    unintended_entity_changes = [eid for eid in original_entities if eid not in changed_entity_ids and original_entities[eid] != edited_entities.get(eid)]
    return {"operations": edit_log, "edge_set": {"before": before, "after": after, "added": added, "removed": removed, "modified": modified, "reversed": reversed_edges}, "unchanged_object_audit": {"unintended_node_geometry_changes": unintended_moves, "unintended_group_geometry_changes": unintended_group_moves, "unintended_entity_changes": unintended_entity_changes, "unintended_legend_changes": original["legend"] != edited["legend"], "passed": not unintended_moves and not unintended_group_moves and not unintended_entity_changes and original["legend"] == edited["legend"]}, "rollback": "Use original/schematic.json as the immutable pre-edit model and rerun without edits."}


def build_document(document: dict, output: str | Path, export: bool = True) -> dict:
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    original = validate_spec(extract_spec(document))
    write_json(output / "original" / "schematic.json", original)
    before_layout = make_layout(original)
    write_json(output / "original" / "layout.json", before_layout)
    edited, edit_log = apply_edits(original, document.get("edits", []))
    write_json(output / "schematic.json", edited)
    base = before_layout if containment_signature(original) == containment_signature(edited) else None
    after_layout = make_layout(edited, base)
    write_json(output / "layout.json", after_layout)
    write_tables(edited, output)
    changes = compare_versions(original, edited, before_layout, after_layout, edit_log)
    write_json(output / "changes.json", changes)
    svg_path = output / "schematic.svg"
    render_svg(edited, after_layout, svg_path)
    validation = validate_layout(edited, after_layout, svg_path)
    if not changes["unchanged_object_audit"]["passed"]:
        validation["errors"].append({"code": "unintended_object_change"})
        validation["status"] = "failed"
    write_json(output / "validation.json", validation)
    export_report = {"status": "not_requested"}
    if export:
        export_report = export_files(svg_path, output)
    write_json(output / "export_report.json", export_report)
    files = []
    for name in ("schematic.svg", "schematic.png", "schematic.pdf", "schematic.json", "layout.json", "tables/entities.csv", "tables/relationships.csv", "tables/sources.csv", "validation.json", "export_report.json", "changes.json", "original/schematic.json", "original/layout.json"):
        path = output / name
        if path.exists():
            files.append({"path": name, "sha256": sha256(path)})
    status = "completed" if validation["status"] == "passed" else ("completed_with_warnings" if validation["status"] == "passed_with_warnings" else "failed")
    return {"case_id": document.get("case_id", "standalone"), "output_contract": copy.deepcopy(document.get("output_contract", {})), "status": status, "skill": {"name": "editable-relationship-schematic", "version": GENERATOR_VERSION}, "files": files, "sources": copy.deepcopy(edited["sources"]), "limitations": ["Source interpretation and relation semantics require human review; geometry checks do not validate scientific truth.", "Entity ratio bars are comparable only within the same unit string; units are not implicitly converted.", "Orthogonal routing reports crossings but does not guarantee a crossing-free layout for every graph.", "CJK rendering requires an installed font; export signatures do not detect missing-glyph boxes."], "changes": changes, "checks": {"geometry": validation, "export": export_report}}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("build", help="Build SVG, PNG, PDF, tables and audits from a case or schematic JSON")
    build.add_argument("--spec", required=True)
    build.add_argument("--output", required=True)
    build.add_argument("--no-export", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = build_document(read_json(args.spec), args.output, export=not args.no_export)
        write_json(Path(args.output) / "result.json", result)
        print(json.dumps({"status": result["status"], "output": str(Path(args.output).resolve())}, ensure_ascii=False))
        return 0 if result["status"] in {"completed", "completed_with_warnings"} else 2
    except (SpecError, OSError, RuntimeError, ImportError, ValueError, ET.ParseError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
