"""Prepare and validate comparisons of existing device screenshots."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import shutil
import sys
from pathlib import Path

from PIL import Image

if __package__:
    from . import review_evidence
    from .asset_review import find_asset_markers, index_canvas
    from .figma_source import node_id
    from .review_checks import _index, _text
    from .web_measure import as_box, scaled_bbox
else:
    import review_evidence
    from asset_review import find_asset_markers, index_canvas
    from figma_source import node_id
    from review_checks import _index, _text
    from web_measure import as_box, scaled_bbox


LEDGER = "inputs/device-comparison.json"
DRAFT_NODE = "待核对同状态的实际可见元素和适用属性。"
DRAFT_REVERSE = "待从原图反查多出内容、遮挡或裁切。"


def _write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _digest(path):
    with path.open("rb") as stream:
        checksum = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()


def _fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _region(image, box):
    return {"image": image, "bbox": list(box)}


def overlap(design_size, screen_size, shift):
    """Translate the screen to the design. Return the shared and remaining areas on both images."""
    dw, dh = design_size
    sw, sh = screen_size
    dx, dy = shift
    x, y = max(0, dx), max(0, dy)
    w, h = min(dw, dx + sw) - x, min(dh, dy + sh) - y
    if w <= 0 or h <= 0:
        raise ValueError("当前锚点下两图没有重叠，请核对位置或截图配对。")
    layout = {"design_bbox": [x, y, w, h], "device_bbox": [x - dx, y - dy, w, h]}
    for side, (width, height) in (("design", design_size), ("device", screen_size)):
        left, top, _, _ = layout[f"{side}_bbox"]
        tails = [[0, 0, width, top], [0, top + h, width, height - top - h],
                 [0, top, left, h], [left + w, top, width - left - w, h]]
        layout[f"{side}_unpaired"] = [rect for rect in tails if min(rect[2:]) > 0]
    return layout


def _crop(image, box):
    x, y, w, h = box
    return image.crop((x, y, x + w, y + h))


def _verified_file(root, name, sha):
    path = (root / name).resolve()
    if not path.is_relative_to(root) or _digest(path) != sha:
        raise ValueError("Figma 快照或参考图与清单不符，请重新取得同一版本的输入。")
    return path


def _design_input(args):
    if not args.figma_snapshot:
        if not args.design or args.frame_id:
            raise ValueError("请提供 --design，或使用 --figma-snapshot 与 --frame-id 指定画板。")
        return args.design, None
    root = args.figma_snapshot.resolve()
    manifest = _load(root / "manifest.json")
    if manifest.get("source") != "figma-rest":
        raise ValueError("需要 figma_source.py 生成的 Figma REST 快照。")
    if not args.frame_id:
        raise ValueError("使用 Figma 快照时请明确指定 --frame-id。")
    frame = node_id(args.frame_id)
    selected = [row for row in manifest["scopes"] if row["frame_id"] == frame]
    if len(selected) != 1:
        raise ValueError("指定画板不在 Figma 快照中。")
    ref = selected[0]["reference"]
    if ref["status"] != "downloaded":
        raise ValueError("指定画板没有可验证的参考图，请改用同版原生导出图。")
    reference = _verified_file(root, ref["path"], ref["sha256"])
    if args.design and _digest(args.design) != ref["sha256"]:
        raise ValueError("同时指定的设计图和快照参考图不一致，请选择本轮基准。")
    snapshot = _verified_file(root, manifest["snapshot"], manifest["snapshot_sha256"])
    page = _load(snapshot)
    if page.get("id") != manifest["page_id"]:
        raise ValueError("快照中的 Figma 页面与清单不一致。")
    nodes, ancestry, visible = index_canvas(page, frame)
    return reference, (snapshot, page, nodes, ancestry, visible, frame, manifest, ref)


def _design_scope(bundle, scope_name, session, design_size, y, original):
    if bundle is None:
        scope = {"scope": scope_name, "source_status": "unavailable", "checks": [],
                 "reason": "只有设计图，当前未取得完整图层树及 Export/Slice 清单。"}
        return scope, [], None
    path, page, nodes, ancestry, visible, frame, manifest, ref = bundle
    tree = "inputs/figma-page.json"
    shutil.copyfile(path, session / tree)
    source = {key: manifest[key] for key in ("file_key", "page_id", "version")}
    source.update(snapshot=tree, frame_id=frame, render_scale=ref["scale"])
    bounds = nodes[frame]["absoluteBoundingBox"]
    targets = {key for key in visible if visible[key] and (key == frame or frame in ancestry[key])}
    try:
        markers = find_asset_markers(page, frame)
    except ValueError as error:
        # Keep the visual layer checklist when the snapshot contains a malformed preset.
        scope = {"scope": scope_name, "source_status": "unavailable", "checks": [], "reason": str(error)}
    else:
        scope = {"scope": scope_name, "source_status": "scanned", "snapshot": tree, "frame_id": frame,
                 "checks": [{"node_id": key, "result": "unverified", "reason": "待核对实际图案和整图使用。"}
                            for key in sorted(markers)]}
        targets.update(markers)
    rows = []
    for key, item in nodes.items():
        if key not in targets:
            continue
        row = {"scope": scope_name, "node_id": key, "name": item.get("name", ""),
               "result": "未验收", "note": DRAFT_NODE}
        b = item.get("absoluteRenderBounds") or item.get("absoluteBoundingBox") or {}
        values = [b.get(field) for field in ("x", "y", "width", "height")]
        if all(type(n) in (int, float) and math.isfinite(n) for n in values) and min(values[2:]) > 0:
            x, top, w, h = values
            s = ref["scale"]
            box = scaled_bbox((x - bounds["x"], top - bounds["y"] - y / s, w, h), (s, s), design_size)
            if min(box[2:]) > 0:
                box[1] += y
                row["design"] = _region(original, box)
        rows.append(row)
    return scope, rows, source


def _original_box(box, normalized, oriented, raw, exif):
    """Map oriented comparison coordinates back to original image pixels."""
    scale = tuple(a / b for a, b in zip(oriented, normalized))
    x, y, w, h = scaled_bbox(box, scale, oriented)
    rw, rh = raw
    transforms = {
        2: (rw - x - w, y, w, h), 3: (rw - x - w, rh - y - h, w, h),
        4: (x, rh - y - h, w, h), 5: (y, x, h, w),
        6: (y, rh - x - w, h, w), 7: (rw - y - h, rh - x - w, h, w),
        8: (rw - y - h, x, h, w),
    }
    return transforms.get(exif, (x, y, w, h))


def _original_info(path):
    with Image.open(path) as source:
        if source.format not in {"PNG", "JPEG"}:
            raise ValueError("请提供 PNG 或 JPEG 原图。")
        return source.size, source.getexif().get(274, 1)


def prepare(args, ui):
    reference, bundle = _design_input(args)
    if not args.page.strip() or not args.device_name.strip():
        raise ValueError("请填写已配对的页面状态和设备分类。")
    if args.mode == "rem" and (args.target_width is not None or args.screenshot_scale is not None or args.already_2x):
        raise ValueError("REM 按设计图宽度等比处理，倍率参数仅用于 PX。")
    if args.mode == "px" and (args.already_2x == (args.screenshot_scale is not None)):
        raise ValueError("PX 请选用 --already-2x 或 --screenshot-scale。")
    if args.screenshot_scale is not None and not math.isfinite(args.screenshot_scale):
        raise ValueError("截图倍率须为有限的正数。")
    if args.mode == "px" and bundle is not None and bundle[-1]["scale"] != 2:
        raise ValueError("PX 模式需使用经核实的 @2x 设计基准。")
    if not 1 <= args.pixel_threshold <= 255 or args.min_area <= 0:
        raise ValueError("像素阈值应在 1 至 255 之间，最小面积须大于零。")
    if args.out.exists() and any(args.out.iterdir()):
        raise ValueError("输出目录非空，请新开验收目录。")
    if reference.resolve() == args.device.resolve():
        raise ValueError("设计图和设备截图须来自不同文件。")
    design_raw, design_exif = _original_info(reference)
    screen_raw, screen_exif = _original_info(args.device)
    if bundle is not None and design_exif != 1:
        raise ValueError("Figma 快照参考图方向与画板坐标不一致。")
    design_source, actual = ui._web_rgb(reference), ui._web_rgb(args.device)
    if bundle is not None and list(design_source.size) != bundle[-1].get("size"):
        raise ValueError("Figma 参考图尺寸与快照清单不一致。")
    width = design_source.width if args.mode == "rem" else args.target_width
    screen, normalization = ui.normalize_device(actual, args.mode, width, args.screenshot_scale, args.already_2x)
    y = args.design_y if args.design_y is not None else 0
    if not 0 <= y < design_source.height:
        raise ValueError("--design-y 超出原设计图。")
    bottom = min(design_source.height, y + screen.height) if args.design_y is not None else design_source.height
    design = design_source.crop((0, y, design_source.width, bottom))
    dx = ui._device_offset_x(design.width, screen.width, args.alignment)
    dy = args.offset_y
    pairing = overlap(design.size, screen.size, (dx, dy))
    _, heat, findings = ui.difference_candidates(
        _crop(design, pairing["design_bbox"]), _crop(screen, pairing["device_bbox"]),
        threshold=args.pixel_threshold, min_area=args.min_area,
    )

    dest = args.out
    inputs = dest / "inputs"
    inputs.mkdir(parents=True)
    original = f"inputs/design-original{reference.suffix.lower()}"
    device = f"inputs/device-original{args.device.suffix.lower()}"
    shutil.copyfile(reference, dest / original)
    shutil.copyfile(args.device, dest / device)
    design.save(dest / "design-prepared.png")
    screen.save(dest / "device-prepared.png")
    overlay = ui.save_overlay_previews(dest, design, screen, args.alignment, dy)
    ui._side_by_side(design, screen).save(dest / "side-by-side.png")
    heat.save(dest / "difference-candidates.png")

    def design_box(box):
        x, top, w, h = box
        return _original_box((x, top + y, w, h), design_source.size, design_source.size, design_raw, design_exif)

    def device_box(box):
        return _original_box(box, screen.size, actual.size, screen_raw, screen_exif)

    for index, finding in enumerate(findings, 1):
        x, top, w, h = (finding["bbox"][key] for key in ("x", "y", "width", "height"))
        d = pairing["design_bbox"]
        a = pairing["device_bbox"]
        screen_box = (x + a[0], top + a[1], w, h)
        finding.update(id="差异-" + "-".join(map(str, screen_box)), device=args.device_name,
                       bbox=as_box(screen_box),
                       design_evidence=_region(original, design_box((x + d[0], top + d[1], w, h))),
                       actual_evidence=_region(device, device_box(screen_box)))
        ui.crop_annotated(screen, finding["bbox"], finding["id"], ui._candidate_crop(dest, index, finding["id"]))
    scope_name = f"{args.page} / {args.device_name}"
    scope, coverage, source = _design_scope(bundle, scope_name, dest, design.size, y, original)
    reverse = []
    for prefix, image, boxes, mapper in (
        ("设备", device, [pairing["device_bbox"], *pairing["device_unpaired"]], device_box),
        ("设计未配对", original, pairing["design_unpaired"], design_box),
    ):
        for i, box in enumerate(boxes, 1):
            reverse.append({"id": f"{prefix}-{i}", "evidence": _region(image, mapper(box)),
                            "result": "未验收", "note": DRAFT_REVERSE})

    draft = {
        "schema_version": 1, "review_status": ui.PENDING_ELEMENT_REVIEW, "page": args.page,
        "device": args.device_name, "mode": args.mode.upper(), "normalization": normalization,
        "coordinate_unit": "归一后像素",
        "design": {"original": original, "source_name": reference.name, "prepared": "design-prepared.png",
                   "size": list(design.size), "source_size": list(design_source.size),
                   "reference_region": as_box((0, y, design.width, design.height))},
        "device_image": {"original": device, "source_name": args.device.name,
                         "prepared": "device-prepared.png", "size": list(screen.size)},
        "overlay": overlay, "automatic_pixel_comparison": True,
        "pixel_comparison_region": {**pairing, "alignment": args.alignment, "offset_y": dy,
                                    "prepared_device_offset_x": dx},
        "pixel_settings": {"threshold": args.pixel_threshold, "min_area": args.min_area},
        "findings": findings, "asset_review": {"scopes": [scope]}, "coverage": coverage,
        "reverse_review": reverse, "candidate_review": [], "issues": [],
        "design_source": source or {"source": "local-image"},
    }
    originals = [original, device] + ([source["snapshot"]] if source else [])
    ledger = {"scope": scope_name, "asset_source": {k: v for k, v in scope.items() if k != "checks"},
              "findings_sha256": _fingerprint(findings), "region": draft["pixel_comparison_region"],
              "coverage": [row["node_id"] for row in coverage],
              "reverse": {row["id"]: row["evidence"] for row in reverse},
              "files": {p: _digest(dest / p) for p in originals}}
    _write(dest / LEDGER, ledger)
    draft["device_review_origin"] = {"manifest": LEDGER, "sha256": _digest(dest / LEDGER)}
    review_evidence.save(draft, dest, design_box=design_box((0, 0, *design.size)))
    _write(dest / "review.json", draft)
    return draft


def validate_export(review, base):
    """Enforce screenshot coverage without altering the existing web and legacy paths."""
    path = base / LEDGER
    source = review.get("device_review_origin")
    if source is None and not path.exists():
        return False
    if (not isinstance(source, dict) or source.get("manifest") != LEDGER
            or not path.is_file() or _digest(path) != source.get("sha256")):
        raise ValueError("设备截图原始比较清单缺失或已变化。")
    record = _load(path)
    if (_fingerprint(review.get("findings", [])) != record["findings_sha256"]
            or review.get("pixel_comparison_region") != record["region"]):
        raise ValueError("设备差异候选或扫描范围已变化，请保留原始记录。")
    if any(_digest(base / name) != checksum for name, checksum in record["files"].items()):
        raise ValueError("本轮截图、设计原图或 Figma 快照已变化。")
    partial = review["review_status"] == "部分验收"
    scopes = _index((review.get("asset_review") or {}).get("scopes"), ("scope",), "设备验收范围")
    scope_name = record["scope"]
    if {k: v for k, v in scopes.get(scope_name, {}).items() if k != "checks"} != record["asset_source"]:
        raise ValueError("设备验收范围与采集记录不一致。")
    coverage = _index(review.get("coverage"), ("scope", "node_id"), "设备逐项覆盖")
    if any((scope_name, key) not in coverage for key in record["coverage"]):
        raise ValueError("设备逐项覆盖缺少画板元素，请保留条目并说明未验收原因。")
    if any(row.get("note") == DRAFT_NODE for row in coverage.values()):
        raise ValueError("设备逐项覆盖仍有模板说明，请记录实际核对结果或阻塞。")
    reverse = _index(review.get("reverse_review"), ("id",), "设备反向复核")
    if reverse.keys() != record["reverse"].keys():
        raise ValueError("设备反向复核缺项，请保留重叠区和全部未配对边缘。")
    for key, row in reverse.items():
        if row.get("evidence") != record["reverse"][key]:
            raise ValueError(f"{key} 的反向复核范围已变化。")
        if row.get("result") not in ({"已复核", "不适用", "未验收"} if partial else {"已复核", "不适用"}):
            raise ValueError(f"{key} 缺少与验收状态相符的反向结论。")
        if _text(row, "note", key) == DRAFT_REVERSE:
            raise ValueError(f"{key} 须填写实际复核结果或未验收原因。")
    return True


def main(argv=None):
    if __package__:
        from . import ui_review
    else:
        import ui_review

    parser = argparse.ArgumentParser(description="按已配对的设计稿与设备截图准备验收证据")
    parser.add_argument("--design", type=Path, help="Figma 设计图 PNG/JPEG")
    parser.add_argument("--figma-snapshot", type=Path, help="可验证的 Figma REST 快照目录")
    parser.add_argument("--frame-id", help="快照中的目标画板 ID")
    parser.add_argument("--device", type=Path, required=True, help="设备原图 PNG/JPEG")
    parser.add_argument("--device-name", required=True, help="设备分类，例如 IOS、安卓、鸿蒙、PAD、PC")
    parser.add_argument("--page", required=True, help="已配对的页面及状态")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--mode", choices=["rem", "px"], required=True)
    parser.add_argument("--target-width", type=int, help="PX 模式已核实的设备 @2x 宽度")
    parser.add_argument("--already-2x", action="store_true")
    parser.add_argument("--screenshot-scale", type=float, help="PX 输入截图的像素/逻辑像素倍率")
    parser.add_argument("--design-y", type=int, help="对应设计长图原始像素中的纵向起点")
    parser.add_argument("--alignment", choices=ui_review.OVERLAY_ALIGNMENTS, default="left")
    parser.add_argument("--offset-y", type=int, default=0, help="设备图相对设计的归一后纵向偏移")
    parser.add_argument("--pixel-threshold", type=int, default=28)
    parser.add_argument("--min-area", type=int, default=36)
    args = parser.parse_args(argv)
    try:
        review = prepare(args, ui_review)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"错误：{error}", file=sys.stderr)
        return 2
    _, _, w, h = review["pixel_comparison_region"]["design_bbox"]
    print(f"扫描重叠区 {w}×{h} px，得到 {len(review['findings'])} 项待核候选。")
    print(f"请复核共同元素、未配对边缘和反向覆盖记录：{args.out / 'review.json'}")
    if location := review["review_evidence"].get("path"):
        print(f"字体取证和独立复核清单：{args.out / location}")
    else:
        print(review["review_evidence"]["reason"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
