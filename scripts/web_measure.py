"""Read-only web capture and measurable candidates for the UI review CLI."""

from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlsplit


MEASURES = {"width", "height", "gap-x", "gap-y", "image-ratio"}
DEVICE_ORIGINAL = "inputs/device-original.png"
RASTER_TYPES = {"image/png", "image/jpeg", "image/webp", "image/avif", "image/gif", "image/bmp"}


def parse_viewport(value):
    match = re.fullmatch(r"([1-9][0-9]{0,3})[xX]([1-9][0-9]{0,3})", value)
    if not match:
        raise ValueError("--viewport 须为宽x高，例如 375x812。")
    return tuple(map(int, match.groups()))


def _number(value):
    return type(value) in (float, int) and math.isfinite(value)


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def load_measurements(path: Path | None, design_size, design_lookup=None):
    if path is None:
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("--measurements 须为 JSON 对象列表。")
    ids = set()
    result = []
    for index, row in enumerate(data, 1):
        context = f"测量配置第 {index} 项"
        if not isinstance(row, dict):
            raise ValueError(f"{context} 须为对象。")
        allowed = {"id", "measure", "selector", "to", "expected", "design_basis", "design_bbox", "tolerance",
                   "node_id", "to_node_id"}
        if row.keys() - allowed:
            raise ValueError(f"{context} 包含未知字段：{', '.join(sorted(row.keys() - allowed))}。")
        name, measure = row.get("id"), row.get("measure")
        if not _text(name) or name in ids or name != name.strip():
            raise ValueError(f"{context} 缺少唯一且无首尾空格的 id。")
        ids.add(name)
        if not isinstance(measure, str) or measure not in MEASURES:
            raise ValueError(f"{context} 需要有效的 measure。")
        if "node_id" in row or "to_node_id" in row:
            if design_lookup is None:
                raise ValueError(f"{context} 指定 Figma 节点需要使用 --figma 或 --figma-snapshot。")
            keys = ("node_id", "to_node_id") if measure.startswith("gap-") else ("node_id",)
            if (measure == "image-ratio" or any(not _text(row.get(key)) for key in keys)
                    or ("to_node_id" in row and len(keys) == 1)
                    or {"expected", "design_basis", "design_bbox"} & row.keys()):
                raise ValueError(f"{context} 请用节点 ID 推算布局，或填写手工设计数值和依据。")
            try:
                row = design_lookup(row, keys)
            except ValueError as error:
                result.append({**row, "design_unverified": str(error)})
                continue
        if not _text(row.get("selector")):
            raise ValueError(f"{context} 需要有效的 measure 和 selector。")
        if measure.startswith("gap-"):
            if not _text(row.get("to")) or row["to"].strip() == row["selector"].strip():
                raise ValueError(f"{context} 需要另一个用于测量间距的 to 选择器。")
        elif "to" in row:
            raise ValueError(f"{context} 只有间距测量可填写 to。")
        if measure == "image-ratio":
            if "expected" in row:
                raise ValueError(f"{context} 的预期宽度从已加载图片的固有比例计算，无需填写 expected。")
        elif (not _number(row.get("expected")) or not _text(row.get("design_basis")) or
              (measure in {"width", "height"} and row["expected"] <= 0)):
            raise ValueError(f"{context} 需要有效的预期数值和设计依据 design_basis。")
        if "design_basis" in row and not _text(row["design_basis"]):
            raise ValueError(f"{context} 的设计依据须为非空字符串。")
        if "design_bbox" in row:
            box = row["design_bbox"]
            if (not isinstance(box, list) or len(box) != 4 or any(type(n) is not int for n in box)
                    or not _fits(box, design_size)):
                raise ValueError(f"{context} 的 design_bbox 须为原设计图内的整数 [x, y, 宽, 高]。")
        tolerance = row.get("tolerance", 0.5)
        if not _number(tolerance) or tolerance < 0:
            raise ValueError(f"{context} 的 tolerance 须为非负数。")
        result.append({**row, "tolerance": tolerance})
    return result


def capture_web(args, viewport, specs, png):
    url = urlsplit(args.url)
    if url.scheme not in ("http", "https") or not url.hostname or url.username is not None:
        raise ValueError("--url 须为不含账号密码的 HTTP(S) 研发页面链接。")
    node = shutil.which("node")
    if node is None:
        raise ValueError("compare-web 需要 Node.js。")
    selectors = {row[key] for row in specs if "design_unverified" not in row
                 for key in ("selector", "to") if key in row}
    if args.component_selector:
        selectors.add(args.component_selector)
    config = {
        "url": args.url, "png": str(png.resolve()), "browser": args.browser, "ready": args.ready,
        "viewport": dict(zip(("width", "height"), viewport)), "dpr": args.dpr,
        "inventory": bool(args.figma or args.figma_snapshot or args.design_evidence),
        "selectors": sorted(selectors), "component": args.component_selector,
    }
    try:
        proc = subprocess.run(
            [node, str(Path(__file__).with_name("capture_web.mjs"))],
            input=json.dumps(config), capture_output=True, encoding="utf-8", timeout=90,
        )
    except subprocess.TimeoutExpired as error:
        raise ValueError("浏览器采集超时，请核对页面或就绪条件。") from error
    if proc.returncode:
        raise ValueError(f"浏览器采集失败：{proc.stderr.strip()[:400] or proc.returncode}")
    return json.loads(proc.stdout)


def screenshot_scale(capture, size):
    css_width, css_height = capture["css_size"]
    factor = size[0] / css_width
    if (list(size) != capture["screenshot_size"] or
            abs(size[1] - css_height * factor) > 1 or
            abs(size[0] - css_width * capture["device_pixel_ratio"]) > 1):
        raise ValueError("实际 PNG 尺寸与网页采集的 CSS 尺寸和倍率不符，无法可靠换算坐标。")
    return factor


def paired_regions(design_size, actual_size):
    width, height = (min(a, b) for a, b in zip(design_size, actual_size))

    def unpaired(size):
        w, h = size
        right = [[width, 0, w - width, height]] if w > width else []
        bottom = [[0, height, w, h - height]] if h > height else []
        return right + bottom

    return {
        "alignment": "top-left",
        "compared_bbox": [0, 0, width, height],
        "design_unpaired": unpaired(design_size),
        "actual_unpaired": unpaired(actual_size),
    }


def _fits(box, size):
    x, y, w, h = box
    return x >= 0 and y >= 0 and w > 0 and h > 0 and x + w <= size[0] and y + h <= size[1]


def scaled_bbox(box, factors, size):
    """Cover the original region after rounding and rounding at image boundaries."""
    x, y, w, h = box
    sx, sy = factors
    left = max(0, math.floor(x * sx))
    top = max(0, math.floor(y * sy))
    right = min(size[0], math.ceil((x + w) * sx))
    bottom = min(size[1], math.ceil((y + h) * sy))
    return [left, top, right - left, bottom - top]


def as_box(values):
    return dict(zip(("x", "y", "width", "height"), values))


def _union(box, other):
    x, y, w, h = box
    xx, yy, ww, hh = other
    left, top = min(x, xx), min(y, yy)
    return [left, top, max(x + w, xx + ww) - left, max(y + h, yy + hh) - top]


def _measure(spec, nodes):
    selected = [nodes.get(spec[key], {"reason": "未采集此选择器。"}) for key in ("selector", "to") if key in spec]
    for key, node in zip(("selector", "to"), selected):
        if node.get("reason"):
            raise ValueError(f"{spec[key]}：{node['reason']}")
    first = selected[0]
    box = first["box"]
    measure = spec["measure"]
    if measure.startswith("gap-"):
        second = selected[1]["box"]
        if selected[1].get("element_key") and selected[1]["element_key"] == first.get("element_key"):
            raise ValueError("两个选择器指向同一个元素，没有相邻间距。")
        axis = 0 if measure == "gap-x" else 1
        value = second[axis] - (box[axis] + box[axis + 2])
        return value, _union(box, second), None
    if measure == "image-ratio":
        image = first.get("image")
        if image is None:
            raise ValueError("未取得已加载 <img> 的固有尺寸。")
        if image.get("mime_type") not in RASTER_TYPES:
            raise ValueError(f"未识别为受支持的位图（{image.get('mime_type') or '类型未知'}），内容框不足以核对图形比例。")
        if image["object_fit"] != "fill":
            raise ValueError(f"object-fit: {image['object_fit']}，内容框尺寸不足以推断图像是否被拉伸。")
        if min(image["content"]) <= 0:
            raise ValueError("图片没有有效内容框。")
        return image["content"][0], box, image
    return box[2 if measure == "width" else 3], box, None


def measure_candidates(specs, capture, raw_size, raw_scale, prepared_size, design_original, device_name):
    """Return all requested checks and the subset exceeding the declared tolerance."""
    scale = prepared_size[0] / capture["css_size"][0]
    checks, findings = [], []
    nodes = capture["nodes"]
    explicit_images = {
        nodes.get(spec.get("selector"), {}).get("image_index")
        for spec in specs if spec["measure"] == "image-ratio"
    }
    automatic = [
        ({"id": f"图片 {index}", "measure": "image-ratio", "selector": node["selector"],
          "tolerance": 0.5, "automatic": True}, {node["selector"]: node}, f"网页图片-{index}")
        for index, node in enumerate(capture.get("images", []), 1)
        if index not in explicit_images
    ]
    for spec, selected, candidate_id in [
        *((spec, nodes, f"网页测量-{spec['id']}") for spec in specs), *automatic
    ]:
        name, measure = spec["id"], spec["measure"]
        item = {**spec, "status": "未测", "unit": "归一后 px"}
        checks.append(item)
        if "design_unverified" in spec:
            item["reason"] = spec["design_unverified"]
            continue
        try:
            actual_css, box, image = _measure(spec, selected)
            if not _fits(box, capture["css_size"]):
                raise ValueError("测量区域未完整出现在网页截图范围内。")
        except ValueError as error:
            item["reason"] = str(error)
            continue
        actual = actual_css * scale
        expected = spec.get("expected")
        basis = spec.get("design_basis", "")
        if image is not None:
            width, height = image["intrinsic"]
            expected = image["content"][1] * scale * width / height
            item["asset"] = image
            basis = "按网页所加载图片自身的固有比例和实测内容框高度推算等比宽度。" + basis
        delta = actual - expected
        item.update(expected=round(expected, 6), actual=round(actual, 6), delta=round(delta, 6), basis=basis,
                    actual_evidence={"image": DEVICE_ORIGINAL, "bbox": scaled_bbox(box, (raw_scale, raw_scale), raw_size)})
        if "design_bbox" in spec:
            item["design_evidence"] = {"image": design_original, "bbox": spec["design_bbox"]}
        if abs(delta) <= spec["tolerance"] + 1e-9:
            item["status"] = "容差内"
            continue
        item.update(status="待确认", candidate_id=candidate_id)
        findings.append({
            "id": candidate_id, "device": device_name, "status": "待确认", "priority": "待评估",
            "kind": "网页测量候选", "description": f"{name} 的 {measure} 超出容差，待对照原图核验。",
            "expected": item["expected"], "actual": item["actual"], "delta": item["delta"],
            "measurement": f"{item['delta']:+g} 归一后 px", "design_basis": basis,
            "bbox": as_box(scaled_bbox(box, (scale, scale), prepared_size)),
            **{key: item[key] for key in ("design_evidence", "actual_evidence") if key in item},
        })
    return checks, findings
