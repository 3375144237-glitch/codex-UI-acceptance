"""Prepare an independent review queue and font evidence without changing export rules."""

import json
from collections import Counter, defaultdict
from itertools import groupby
from pathlib import Path

from PIL import Image

if __package__:
    from .asset_review import _bounds, _contains, _intersects, find_asset_markers, index_canvas
    from .web_measure import scaled_bbox
else:
    from asset_review import _bounds, _contains, _intersects, find_asset_markers, index_canvas
    from web_measure import scaled_bbox


EVIDENCE = "internal/review-evidence.json"
TEXT_CHECKS = ["固定文案与状态", "可见字形与笔画", "字重", "倾斜", "字号", "行高", "字距", "文字颜色"]
LAYER_CHECKS = ["有无与状态", "原位边界与间距", "颜色与可见外框", "图案与素材", "遮挡与裁切"]
BAND_CHECKS = ["多出或缺失元素", "重复实例与层级", "裁切与遮挡", "细描边与低对比差异", "未配对边缘"]


def _region(image, box):
    return {"image": image, "bbox": box}


def _intersection(first, second):
    x = max(first[0], second[0])
    y = max(first[1], second[1])
    right = min(first[0] + first[2], second[0] + second[2])
    bottom = min(first[1] + first[3], second[1] + second[3])
    return [x, y, right - x, bottom - y] if right > x and bottom > y else None


def _bands(source, name, box, checks):
    x, y, width, height = box
    rows = []
    # Overlap keeps content at a boundary visible in both regions.
    while y < box[1] + height:
        h = min(900, box[1] + height - y)
        rows.append({"id": f"{name}-{len(rows) + 1}", "region": _region(source, [x, y, width, h]),
                     "checks": checks, "status": "待复核"})
        if y + h >= box[1] + height:
            break
        y += h - 64
    return rows


def _font_style(style):
    keys = ("fontFamily", "fontPostScriptName", "fontWeight", "fontSize", "italic",
            "letterSpacing", "lineHeightPx", "lineHeightPercent", "lineHeightUnit")
    return {key: style[key] for key in keys if style.get(key) is not None}


def _figma_text(node):
    style = _font_style(node.get("style") or {})
    if isinstance(node.get("fontName"), dict):
        style["fontName"] = node["fontName"]
    style.update({key: node[key] for key in ("fontSize", "letterSpacing", "lineHeight") if key in node})
    table = node.get("styleOverrideTable") or {}
    runs = []
    start = 0
    for code, entries in groupby(node.get("characterStyleOverrides") or []):
        end = start + sum(1 for _ in entries)
        if code:
            override = _font_style(table.get(str(code)) or {})
            runs.append({"start": start, "end": end, "override": override})
        start = end
    evidence = {"source": "figma-text", "text": node.get("characters"), "style": style,
                "override_runs": runs, "font_file": "未确认"}
    if any(not run["override"] for run in runs):
        evidence["note"] = "混合样式部分字段未读到，不能用默认样式替代。"
    elif not style and not runs:
        evidence["note"] = "文字属性不可用，按设计原图核对可见字形。"
    return evidence


def _design_information(review, base):
    scope = review["asset_review"]["scopes"][0]
    source = review.get("design_source") or {}
    if scope["source_status"] == "scanned":
        snapshot, frame = scope["snapshot"], scope["frame_id"]
    elif source.get("snapshot") and source.get("frame_id"):
        snapshot, frame = source["snapshot"], source["frame_id"]
    else:
        return {}, {}, "image_only"
    canvas = json.loads((base / snapshot).read_text(encoding="utf-8"))
    nodes, ancestry, visible = index_canvas(canvas, frame)
    try:
        markers = set(find_asset_markers(canvas, frame))
        unknown_assets = False
    except ValueError:
        # A malformed preset may still record an explicit mark. Keep it separate from readable text.
        markers = {key for key, n in nodes.items() if visible[key]
                   and (n["type"] == "SLICE" or bool(n.get("exportSettings")))}
        unknown_assets = True
    slices = {}
    frame_bounds = _bounds(nodes[frame])
    for key in markers:
        if nodes[key]["type"] == "SLICE":
            try:
                bounds = _bounds(nodes[key])
            except ValueError:
                unknown_assets = True
            else:
                if _intersects(frame_bounds, bounds):
                    slices[key] = bounds

    def asset_owner(key):
        if key in markers:
            return key
        if parent := next((item for item in reversed(ancestry[key]) if item in markers), None):
            return parent
        if not slices:
            return None
        node = nodes[key]
        try:
            bounds = _bounds({**node, "absoluteBoundingBox": node.get("absoluteRenderBounds") or node.get("absoluteBoundingBox")})
        except ValueError:
            return None
        return next((item for item, outer in sorted(slices.items()) if _contains(outer, bounds)), None)

    owners = {row["node_id"]: asset_owner(row["node_id"]) for row in review["coverage"] if row["node_id"] in nodes}
    return nodes, owners, "asset_scope_unverified" if unknown_assets else "figma_tree"


def _web_fonts(review, capture, actual_size, actual_box):
    if not capture:
        return {"status": "screenshot_only", "reason": "实机只核对可见字形，实际字体文件未确认。"}, [], {}
    data = capture.get("font_evidence") or {"status": "unavailable", "reason": "本次浏览器未返回渲染字体。"}
    context = {key: value for key, value in data.items() if key != "rows"}
    factor = capture["screenshot_pixels_per_css_pixel"]
    actual = review["device_image"]["original"]
    rows = []
    by_node = defaultdict(list)
    tag_counts = Counter((row.get("node_id") or "").replace("-", ":") for row in capture.get("tagged", []))
    for entry in data.get("rows", []):
        box = scaled_bbox(entry["box"], (factor, factor), actual_size)
        if not (visible_box := _intersection(box, actual_box)):
            continue
        node_id = (entry.get("node_id") or "").replace("-", ":")
        row = {key: value for key, value in entry.items() if key != "box"}
        row.update(actual=_region(actual, visible_box), font_file="未确认",
                   fonts=entry.get("fonts", []), status=entry.get("status", "unavailable"))
        if row["status"] == "unavailable":
            row["reason"] = "未取得此节点实际渲染的字体，继续核对原图。"
        rows.append(row)
        if node_id and tag_counts[node_id] == 1:
            by_node[node_id].append(row)
    return context, rows, by_node


def build(review, base, font_evidence=None, design_box=None):
    design = review["design"]["original"]
    actual = review["device_image"]["original"]
    with Image.open(base / design) as image:
        design_size = image.size
    with Image.open(base / actual) as image:
        actual_size = image.size
    capture = review.get("web_capture")
    actual_box = (capture or {}).get("component_bbox") or [0, 0, *actual_size]
    design_box = design_box or [0, 0, *design_size]
    nodes, owners, design_status = _design_information(review, base)
    font_context, observed, font_by_node = _web_fonts(
        review, {**capture, "font_evidence": font_evidence} if capture else None, actual_size, actual_box)
    expected, forward = [], []
    for row in review["coverage"]:
        key = row["node_id"]
        node = nodes.get(key, {})
        owner = owners.get(key)
        if owner and owner != key:
            continue
        kind = node.get("type", "UNKNOWN")
        task = {name: row[name] for name in ("node_id", "name", "design", "actual") if name in row}
        checks = ["整图内容、原位与边界"] if owner else TEXT_CHECKS if kind == "TEXT" else LAYER_CHECKS
        task.update(kind="MARKED_ASSET" if owner else kind, checks=checks, status="待复核")
        forward.append(task)
        if kind == "TEXT" and not owner:
            font = {**_figma_text(node), **task}
            matches = font_by_node.get(key, [])
            if row.get("matching") == "tagged" and len(matches) == 1 and matches[0]["selector"] == row["selector"]:
                font["web_selector"] = matches[0]["selector"]
            expected.append(font)
    return {
        "schema_version": 1,
        "scope": review["asset_review"]["scopes"][0]["scope"],
        "page": review["page"],
        "source": "web" if capture else "device",
        "review_status": "待复核",
        "note": "独立复核读原图与设计依据。待复核清单、字体名称和布局信息不自动判定差异。",
        "font_evidence": {"design_status": design_status, "actual_status": font_context,
                          "design_text": expected, "web_text": observed},
        "design_to_actual": {"nodes": forward, "bands": _bands(design, "设计", design_box, BAND_CHECKS)},
        "actual_to_design": _bands(actual, "实际", actual_box, BAND_CHECKS),
    }


def save(review, base: Path, *, font_evidence=None, design_box=None):
    """Auxiliary evidence failures leave original capture and official output paths usable."""
    try:
        evidence = build(review, base, font_evidence, design_box)
        path = base / EVIDENCE
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, SyntaxError):
        review["review_evidence"] = {"status": "unavailable", "reason": "辅助清单生成失败，请按原图手动复核。"}
    else:
        review["review_evidence"] = {"status": "ready", "path": EVIDENCE}
