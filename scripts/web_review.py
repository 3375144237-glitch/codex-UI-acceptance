"""Keep the two directions of a Figma/web review tied to the captured originals."""

import hashlib
import json
import math
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from PIL import Image

if __package__:
    from . import web_design, web_measure
    from .asset_review import index_canvas
    from .review_checks import Evidence, _index, _linked_issue_ids, _text
else:
    import web_design
    import web_measure
    from asset_review import index_canvas
    from review_checks import Evidence, _index, _linked_issue_ids, _text


LEDGER = "inputs/web-review.json"
ENV = ("url", "requested_state", "viewport", "device_pixel_ratio", "visual_viewport_scale")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _region(image, box):
    return {"image": image, "bbox": list(box)}


def _boxed(x, y, w, h, scale, size):
    if not all(type(n) in (int, float) and math.isfinite(n) for n in (x, y, w, h)):
        return None
    if w <= 0 or h <= 0:
        return None
    box = web_measure.scaled_bbox((x, y, w, h), (scale, scale), size)
    return box if min(box[2:]) > 0 else None


def initialize(review, base):
    scope = review["asset_review"]["scopes"][0]
    nodes, wanted = {}, set()
    origin = None
    if scope["source_status"] == "scanned":
        frame = scope["frame_id"]
        canvas = json.loads((base / scope["snapshot"]).read_text(encoding="utf-8"))
        nodes, ancestry, visible = index_canvas(canvas, frame)
        wanted = {key for key in nodes if visible[key] and (key == frame or frame in ancestry[key])}
        wanted.update(item["node_id"] for item in scope["checks"])
        origin = nodes[frame]["absoluteBoundingBox"]
    design = review["design"]["original"]
    actual = review["device_image"]["original"]
    dw, dh = review["design"]["size"]
    capture = review["web_capture"]
    aw, ah = capture["screenshot_size"]
    scale = capture["screenshot_pixels_per_css_pixel"]
    tagged = defaultdict(list)
    for hit in capture.get("tagged", []):
        tagged[hit["node_id"].replace("-", ":")].append(hit)
    # Layout matches are suggestions. Visibility and the corresponding role still need review.
    coverage = []
    for key, node in nodes.items():
        if key not in wanted:
            continue
        row = {"scope": scope["scope"], "node_id": key, "name": node.get("name"),
               "result": "未验收", "note": "待核对对应元素及实际显示。"}
        bounds = node.get("absoluteRenderBounds") or node.get("absoluteBoundingBox") or {}
        if all(type(bounds.get(k)) in (int, float) for k in ("x", "y", "width", "height")):
            box = _boxed(bounds["x"] - origin["x"], bounds["y"] - origin["y"],
                         bounds["width"], bounds["height"], 2, (dw, dh))
            if box:
                row["design"] = _region(design, box)
        matches = tagged.get(key, [])
        row["matching"] = "unmatched"
        if len(matches) == 1 and "box" in matches[0]:
            hit = matches[0]
            if box := _boxed(*hit["box"], scale, (aw, ah)):
                row.update(matching="tagged", selector=hit["selector"], actual=_region(actual, box))
        elif len(matches) > 1:
            row.update(matching="ambiguous", note="网页上有多个相同图层 ID，待核对。")
        if row["matching"] == "unmatched":
            row["note"] = matches[0].get("reason", "没有可用的对应区域，待按截图核对。") if matches else "未找到同 ID 的网页标记，可按截图补对位。"
        coverage.append(row)
    reverse = []
    band = max(1, round(capture.get("viewport", capture["css_size"])[1] * scale))
    left, top, width, height = capture.get("component_bbox", (0, 0, aw, ah))
    bottom = top + height
    for index, y in enumerate(range(top, bottom, band), 1):
        reverse.append({"id": f"网页-{index}", "evidence": _region(actual, (left, y, width, min(band, bottom - y)))})
    for i, box in enumerate(review["pixel_comparison_region"]["design_unpaired"], 1):
        reverse.append({"id": f"设计未配对-{i}", "evidence": _region(design, box)})
    for row in reverse:
        row.update(result="未验收", note="待复核多出内容、遮挡或裁切。")
    env = {**{key: capture.get(key) for key in ENV}, "mode": review["mode"],
           "target_width": review["device_image"]["size"][0]}
    if capture.get("component_selector"):
        env.update(component_selector=capture["component_selector"], target_width=capture["normalized_page_width"])
    source_path = base / web_design.TRACE
    source = json.loads(source_path.read_text(encoding="utf-8"))
    observed = source["used"]
    baseline = review.get("design_baseline") or observed
    identity = {key: baseline.get(key) for key in ("file_key", "frame_id", "version")}
    identity.update(snapshot_sha256=digest(base / scope["snapshot"]) if scope.get("snapshot") else None,
                    reference_sha256=digest(base / design))
    ledger = {
        "schema_version": 1, "scope": scope["scope"], "time": capture.get("time"), "environment": env,
        "browser": capture.get("browser"),
        "baseline": identity, "rest_baseline": "design_baseline" in review,
        "design_source_sha256": digest(source_path),
        "asset_source": {key: scope[key] for key in ("source_status", "snapshot", "frame_id") if key in scope},
        "design": {"image": design, "sha256": identity["reference_sha256"]},
        "actual": {"image": actual, "sha256": digest(base / actual)},
        "candidate_sha256": _fingerprint(review["findings"]),
        "measurements_sha256": _fingerprint(review["web_measurements"]),
        "nodes": [row["node_id"] for row in coverage],
        "draft_notes": {row["node_id"]: row["note"] for row in coverage},
        "reverse": [{"id": row["id"], "evidence": row["evidence"]} for row in reverse],
    }
    if capture.get("component_bbox"):
        ledger["actual"]["scope_bbox"] = capture["component_bbox"]
    path = base / LEDGER
    path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    review.update(coverage=coverage, reverse_review=reverse, issues=[], candidate_review=[],
                  web_review_origin={"manifest": LEDGER, "sha256": digest(path)},
                  unmatched_web_tags=[hit for key, hits in tagged.items() if key not in wanted for hit in hits])


def _fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def tracked_measurements(review):
    checks = {row["candidate_id"]: row for row in review.get("web_measurements", [])
              if row.get("candidate_id") and not row.get("automatic")}
    tracked = defaultdict(list)
    for decision in review.get("candidate_review", []):
        candidate = checks.get(decision["candidate_id"])
        if candidate is not None and decision["result"] == "登记问题":
            for issue in _linked_issue_ids(decision, "数值候选"):
                tracked[issue].append(_measure_key(candidate))
    return dict(tracked)


def _measure_key(row):
    keys = ("id", "measure", "selector", "to", "node_id", "to_node_id", "tolerance")
    return [*(row.get(key) for key in keys), row.get("expected") if row.get("measure") != "image-ratio" else None]


def _read_origin(review, base, required=False):
    record = review.get("web_review_origin")
    path = (base / LEDGER).resolve()
    if record is None and not required and not path.exists() and not (base / web_design.TRACE).exists():
        return None
    if not isinstance(record, dict):
        raise ValueError("缺少本轮自动覆盖清单的原始记录。")
    path = (base / _text(record, "manifest", "网页核验")).resolve()
    if digest(path) != record.get("sha256"):
        raise ValueError("网页自动覆盖清单已变化。")
    ledger = json.loads(path.read_text(encoding="utf-8"))
    origin = path.parent.parent
    for side in ("design", "actual"):
        record = ledger[side]
        original = (origin / record["image"]).resolve()
        if digest(original) != record["sha256"]:
            raise ValueError(f"{side} 原图内容已变化，须使用本轮采集的原图。")
        record["path"] = original
    return ledger


def _region_from(evidence, row, key, side, context):
    path, box = evidence.region(row, key, context)
    if path != side["path"]:
        raise ValueError(f"{context} 须使用本轮采集的{('设计参考图' if key == 'design' else '网页原始截图')}。")
    if limit := side.get("scope_bbox"):
        x, y, w, h = box
        left, top, width, height = limit
        if not (left <= x and top <= y and x + w <= left + width and y + h <= top + height):
            raise ValueError(f"{context} 的证据超出本轮组件范围。")
    return path, box


def _draft_note(row, context, defaults=()):
    if _text(row, "note", context) in defaults:
        raise ValueError(f"{context} 仍为自动生成的待核说明，请补充实际复核结论。")


def checked_pairs(review, base, ledger):
    """Return issue-linked pairs. Images embedded in the workbook come from these regions."""
    evidence = Evidence(base)
    pairs = defaultdict(list)
    for row in review.get("coverage", []):
        if row["result"] in ("通过", "差异"):
            context = f"{row['scope']} / {row['node_id']}"
            _draft_note(row, context, (ledger["draft_notes"].get(row["node_id"]),))
            design = _region_from(evidence, row, "design", ledger["design"], context)
            actual = _region_from(evidence, row, "actual", ledger["actual"], context)
            for issue in _linked_issue_ids(row, context):
                pairs[issue].append((design, actual))
    return pairs


def _check_capture(review, base, ledger):
    if (base / LEDGER).resolve() != (base / review["web_review_origin"]["manifest"]).resolve():
        raise ValueError("须引用该验收目录的网页采集记录。")
    if _fingerprint(review.get("findings", [])) != ledger["candidate_sha256"]:
        raise ValueError("自动差异候选已被删改。请用 candidate_review 记录复核结论。")
    if _fingerprint(review.get("web_measurements", [])) != ledger["measurements_sha256"]:
        raise ValueError("网页实测记录已被删改。请保留原始测量值。")
    if "design_source_sha256" in ledger:
        if digest(base / web_design.TRACE) != ledger["design_source_sha256"]:
            raise ValueError("本轮设计来源记录已变化。")
        source = ledger["asset_source"]
        scopes = (review.get("asset_review") or {}).get("scopes") or []
        if not any(scope.get("scope") == ledger["scope"]
                   and all(scope.get(key) == value for key, value in source.items()) for scope in scopes):
            raise ValueError("设计覆盖范围与本轮采集时的来源不一致。")
        if source.get("snapshot") and digest(base / source["snapshot"]) != ledger["baseline"]["snapshot_sha256"]:
            raise ValueError("本轮设计图层树已变化。")
    if ("design_source_sha256" not in ledger or ledger.get("rest_baseline")) and any(
        (review.get("design_baseline") or {}).get(k) != v for k, v in ledger["baseline"].items()
    ):
        raise ValueError("本轮设计与网页采集记录所用的 Figma 基准不一致。")


def validate_export(review, base):
    ledger = _read_origin(review, base)
    if ledger is None:
        return None
    _check_capture(review, base, ledger)
    coverage = _index(review.get("coverage"), ("scope", "node_id"), "自动覆盖清单")
    if missing := set(ledger["nodes"]) - {node for scope, node in coverage if scope == ledger["scope"]}:
        raise ValueError(f"自动覆盖清单缺少 {len(missing)} 个图层，无法核对的图层请保留「未验收」及原因。")
    reverse = _index(review.get("reverse_review"), ("id",), "反向覆盖清单")
    if set(reverse) != {row["id"] for row in ledger["reverse"]}:
        raise ValueError("反向覆盖清单缺项，须保留全部截图区段。")
    for original in ledger["reverse"]:
        name = original["id"]
        row = reverse[name]
        if row.get("evidence") != original["evidence"]:
            raise ValueError(f"{name} 的反向覆盖截图或范围已变化。")
        result = row.get("result")
        if result not in {"已复核", "未验收", "不适用"}:
            raise ValueError(f"{name} 缺少反向复核结论。")
        if result == "未验收" and review.get("review_status") != "部分验收":
            raise ValueError(f"{name} 尚未反向复核，不能作为完整验收出表。")
        _draft_note(row, name, ("待复核多出内容、遮挡或裁切。",))
    return checked_pairs(review, base, ledger)


def validate_repair(review, base, baseline, baseline_base):
    """Check capture provenance for the old issue instances before allowing writeback."""
    if not baseline.get("web_review_origin"):
        return None
    previous = _read_origin(baseline, baseline_base, required=True)
    fix = review["fix"]
    verified = ([row for row in fix["checks"] if row["result"] in {"通过", "仍有差异"}]
                + [row for row in fix["regressions"] if row["result"] != "未复验"])
    if not verified and not review.get("issues"):
        return None
    current = _read_origin(review, base, required=True)
    _check_capture(review, base, current)
    if current["baseline"] != previous["baseline"] or current["environment"] != previous["environment"]:
        raise ValueError("修后采集的设计版本、页面状态或视口与修前不同，不能关闭原问题。")
    if _captured_at(current) <= _captured_at(previous):
        raise ValueError("修后证据须来自修前之后的新采集。")
    old_rows = baseline["coverage"]
    old_instances = {(issue, row["scope"], row["node_id"]): row for row in old_rows
                     if row.get("result") == "差异" for issue in _linked_issue_ids(row, "修前差异")}
    evidence = Evidence(base)
    previous_evidence = Evidence(baseline_base)
    design_hashes = {previous["design"]["path"]: previous["design"]["sha256"]}
    required_measurements = baseline.get("web_tracked_measurements", tracked_measurements(baseline))
    current_measurements = {tuple(_measure_key(row)): row for row in review.get("web_measurements", [])}
    for row in verified:
        context = row.get("issue_id") or row.get("region") or "修后复验"
        design = _region_from(evidence, row, "design", current["design"], context)
        after = _region_from(evidence, row, "after", current["actual"], context)
        if "node_id" not in row:
            before = evidence.region(row, "before", context)
            paths = {previous_evidence.region(r, "actual", context)[0] for r in old_rows
                     if r["scope"] == row["scope"] and r.get("actual")}
            if before[0] not in paths:
                raise ValueError(f"{context} 回归复核须使用原有效修前截图。")
            continue
        before = old_instances.get((row["issue_id"], row["scope"], row["node_id"]))
        if not before:
            raise ValueError(f"{context} 找不到原问题的逐项记录。")
        old_design = previous_evidence.region(before, "design", context)
        if old_design[0] not in design_hashes:
            design_hashes[old_design[0]] = digest(old_design[0])
        if design[1] != old_design[1] or design_hashes[old_design[0]] != current["design"]["sha256"]:
            raise ValueError(f"{context} 须复核原问题的同一设计区域。")
        if row["result"] == "通过":
            old_actual = previous_evidence.region(before, "actual", context)
            if _same_pixels(old_actual, after):
                raise ValueError(f"{context} 修后区域与修前截图像素相同，不能据此标为已修复。")
            for key in required_measurements.get(row["issue_id"], []):
                current_check = current_measurements.get(tuple(key), {})
                if current_check.get("status") != "容差内":
                    raise ValueError(f"{context} 的原测量「{key[0]}」仍有差异或未完成同项复测，不能关闭。")
    return current


def _captured_at(ledger):
    value = datetime.fromisoformat(_text(ledger, "time", "网页采集").replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError("网页采集时间须保留时区。")
    return value


def _same_pixels(first, second):
    def pixels(source):
        path, (x, y, w, h) = source
        with Image.open(path) as image:
            return image.convert("RGB").crop((x, y, x + w, y + h)).tobytes()
    return first[1][2:] == second[1][2:] and pixels(first) == pixels(second)
