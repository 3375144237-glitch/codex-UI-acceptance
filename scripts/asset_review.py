"""Check that Figma export and slice markers are accounted for in each review scope."""

from __future__ import annotations

import json
import math
import xml.etree.ElementTree as ET
from io import BytesIO
from pathlib import Path

from PIL import Image


def _required_text(row, key, context):
    value = row.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{context} 缺少 {key}。")
    return value.strip()


def _bounds(node):
    bounds = node.get("absoluteBoundingBox")
    fields = ("x", "y", "width", "height")
    if not isinstance(bounds, dict) or any(
        type(bounds.get(k)) not in (int, float) or not math.isfinite(bounds[k]) for k in fields
    ):
        raise ValueError(f"节点 {node['id']} 缺少有效的 Figma 绝对边界。")
    x, y, width, height = (bounds[k] for k in fields)
    return (x, y, x + width, y + height)


def _intersects(a, b):
    return max(a[0], b[0]) < min(a[2], b[2]) and max(a[1], b[1]) < min(a[3], b[3])


def _contains(outer, inner):
    return outer[0] <= inner[0] <= inner[2] <= outer[2] and outer[1] <= inner[1] <= inner[3] <= outer[3]


def index_canvas(page, frame_id):
    if not isinstance(page, dict) or page.get("type") != "CANVAS" or not isinstance(page.get("children"), list):
        raise ValueError("需要完整的 Figma CANVAS 图层树，包括画板外的 Slice。")
    nodes = {}
    ancestry = {}
    visible = {}
    stack = [(page, (), True)]
    while stack:
        node, parents, shown = stack.pop()
        if not isinstance(node, dict):
            raise ValueError("Figma 图层树存在无效节点。")
        node_id = _required_text(node, "id", "Figma 节点")
        _required_text(node, "type", f"Figma 节点 {node_id}")
        if node_id in nodes:
            raise ValueError(f"Figma 图层树存在重复节点 {node_id}。")
        nodes[node_id] = node
        ancestry[node_id] = parents
        visible[node_id] = shown and node.get("visible", True) is not False
        children = node.get("children", [])
        if not isinstance(children, list):
            raise ValueError(f"Figma 节点 {node_id} 的子层记录无效。")
        stack.extend((child, (*parents, node_id), visible[node_id]) for child in reversed(children))
    frame = nodes.get(frame_id)
    if not frame or frame is page or not visible[frame_id]:
        raise ValueError(f"找不到可见的目标画板 {frame_id}。")
    return nodes, ancestry, visible


def visible_frame_nodes(page, frame_id):
    nodes, ancestry, visible = index_canvas(page, frame_id)
    return {key for key in nodes if visible[key] and (key == frame_id or frame_id in ancestry[key])}


def find_asset_markers(page, frame_id):
    """Find marked nodes in the frame and visible Slice layers crossing it on the canvas."""
    nodes, ancestry, visible = index_canvas(page, frame_id)
    frame_bounds = _bounds(nodes[frame_id])
    marked = {}
    slices = {}
    for node_id, node in nodes.items():
        if node is page or not visible[node_id]:
            continue
        in_scope = node_id == frame_id or frame_id in ancestry[node_id] or node_id in ancestry[frame_id]
        is_slice = node["type"] == "SLICE"
        if not in_scope and (not is_slice or not _intersects(frame_bounds, _bounds(node))):
            continue
        settings = node.get("exportSettings", [])
        if not isinstance(settings, list) or any(not isinstance(item, dict) for item in settings):
            raise ValueError(f"节点 {node_id} 的 Figma 导出设置无效。")
        if not is_slice and not settings:
            continue
        formats = [_required_text(item, "format", f"节点 {node_id} 的导出设置").upper() for item in settings]
        marked[node_id] = (formats or ["PNG"], ancestry[node_id])
        if is_slice:
            slices[node_id] = _bounds(node)
    if slices:
        for node_id, (formats, parents) in marked.items():
            node = nodes[node_id]
            render_bounds = node.get("absoluteRenderBounds") or node.get("absoluteBoundingBox")
            if render_bounds is None:
                continue
            inner = _bounds({**node, "absoluteBoundingBox": render_bounds})
            enclosing = tuple(
                slice_id for slice_id, outer in slices.items()
                if slice_id != node_id and _contains(outer, inner)
            )
            marked[node_id] = (formats, parents + enclosing)
    return marked


def _verify_asset_format(data, fmt, context):
    if fmt == "SVG":
        try:
            if ET.fromstring(data).tag not in {"svg", "{http://www.w3.org/2000/svg}svg"}:
                raise ValueError
        except (ET.ParseError, ValueError) as error:
            raise ValueError(f"{context} 需要原样导出的 SVG。") from error
    elif fmt == "PDF":
        if not data.startswith(b"%PDF-"):
            raise ValueError(f"{context} 需要原样导出的 PDF。")
    else:
        expected = "JPEG" if fmt == "JPG" else fmt
        try:
            with Image.open(BytesIO(data)) as image:
                if image.format != expected:
                    raise ValueError
                image.verify()
        except (OSError, ValueError, SyntaxError) as error:
            raise ValueError(f"{context} 需要有效的 {fmt} 图片。") from error


def validate_asset_review(review, base: Path, *, implementation=False):
    """Require every design mark to have a traceable outcome before delivery."""
    asset_review = review.get("asset_review") if isinstance(review, dict) else None
    scopes = asset_review.get("scopes") if isinstance(asset_review, dict) else None
    if not isinstance(scopes, list) or not scopes:
        raise ValueError("缺少切图核对 asset_review.scopes，须逐范围扫描 Figma Export 和 Slice。")
    issues = review.get("issues", [])
    if not isinstance(issues, list):
        raise ValueError("issues 必须是列表。")
    issue_ids = {
        row["id"].strip() for row in issues
        if isinstance(row, dict) and isinstance(row.get("id"), str)
    }
    seen = set()
    markers = 0
    snapshots = {}

    def require_partial(context):
        if implementation:
            raise ValueError(f"{context} 尚未完成整块切图核验，不能交付实现。")
        if review.get("review_status") != "部分验收":
            raise ValueError(f"{context} 尚未核实，须标为「部分验收」。")

    for scope in scopes:
        if not isinstance(scope, dict):
            raise ValueError("切图核对范围必须是对象。")
        name = _required_text(scope, "scope", "切图核对范围")
        if name in seen:
            raise ValueError(f"切图核对范围重复 {name}。")
        seen.add(name)
        status = scope.get("source_status")
        checks = scope.get("checks")
        if not isinstance(checks, list):
            raise ValueError(f"{name} 缺少逐项切图核对 checks。")
        if status == "unavailable":
            _required_text(scope, "reason", name)
            if checks:
                raise ValueError(f"{name} 未能扫描设计，不能声明已扫描的标记。")
            require_partial(name)
            continue
        if status != "scanned":
            raise ValueError(f"{name} 的切图扫描状态须为 scanned 或 unavailable。")
        snapshot = base / _required_text(scope, "snapshot", name)
        frame_id = _required_text(scope, "frame_id", name)
        cache_key = (snapshot.resolve(), frame_id)
        if cache_key not in snapshots:
            page = json.loads(snapshot.read_text(encoding="utf-8"))
            snapshots[cache_key] = find_asset_markers(page, frame_id)
        marked = snapshots[cache_key]
        markers += len(marked)
        indexed = {}
        for check in checks:
            if not isinstance(check, dict):
                raise ValueError(f"{name} 的切图核对记录必须是对象。")
            node_id = _required_text(check, "node_id", name)
            if node_id in indexed:
                raise ValueError(f"{name} 的切图节点 {node_id} 重复。")
            indexed[node_id] = check
        if marked.keys() != indexed.keys():
            missing = ", ".join(sorted(marked.keys() - indexed.keys())) or "无"
            extra = ", ".join(sorted(indexed.keys() - marked.keys())) or "无"
            raise ValueError(f"{name} 的切图核对未与 Figma 对齐（遗漏 {missing}，多出 {extra}）。")
        for node_id, check in indexed.items():
            context = f"{name} 切图 {node_id}"
            result = check.get("result")
            if result == "whole":
                _required_text(check, "usage", context)
                formats, _ = marked[node_id]
                index = check.get("export_index", formats.index("PNG") if "PNG" in formats else 0)
                if type(index) is not int or not 0 <= index < len(formats):
                    raise ValueError(f"{context} 的导出设置序号无效。")
                original = (base / _required_text(check, "design_asset", context)).read_bytes()
                actual = (base / _required_text(check, "used_asset", context)).read_bytes()
                _verify_asset_format(original, formats[index], context)
                if actual != original:
                    raise ValueError(f"{context} 的实现素材与 Figma 原导出文件不同。")
            elif result == "covered_by":
                parent = _required_text(check, "parent_id", context)
                _required_text(check, "usage", context)
                if parent not in marked[node_id][1] or indexed.get(parent, {}).get("result") != "whole":
                    raise ValueError(f"{context} 只能归入通过核验的整块祖先素材或完整覆盖它的 Slice。")
            elif result == "issue":
                if implementation:
                    raise ValueError(f"{context} 仍有已确认的切图问题，不能交付实现。")
                _required_text(check, "reason", context)
                if _required_text(check, "issue_id", context) not in issue_ids:
                    raise ValueError(f"{context} 的切图问题必须关联正式问题 ID。")
            elif result == "unverified":
                _required_text(check, "reason", context)
                require_partial(context)
            else:
                raise ValueError(f"{context} 缺少有效核对结论。")
    return len(seen), markers
