"""Check evidence and issue completeness for acceptance and repair handoff."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from PIL import Image

if __package__:
    from .asset_review import find_asset_markers, visible_frame_nodes
else:
    from asset_review import find_asset_markers, visible_frame_nodes


FINAL_HEADERS = ["设备", "截图", "问题描述", "优先级", "验收状态", "备注"]
OPEN_STATUSES = {"待修复", "修复中"}
CLOSED_STATUSES = {"已修复", "不修复"}


def _text(row, field, context):
    value = row.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{context} 缺少 {field}。")
    return value.strip()


def _rows(rows, context):
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError(f"{context} 须为对象列表。")
    return rows


def _index(rows, fields, context):
    found = {}
    for row in _rows(rows, context):
        values = tuple(_text(row, field, context) for field in fields)
        key = values[0] if len(values) == 1 else values
        if key in found:
            raise ValueError(f"{context} 存在重复项 {key}。")
        found[key] = row
    return found


def _linked_issue_ids(row, context):
    ids = row.get("issue_ids")
    single = row.get("issue_id")
    if ids is None:
        ids = [_text(row, "issue_id", context)] if single else []
    elif single or not isinstance(ids, list) or any(not isinstance(i, str) or not i.strip() for i in ids):
        raise ValueError(f"{context} 的 issue_id 和 issue_ids 须择一填写有效问题 ID。")
    return {i.strip() for i in ids}


class Evidence:
    def __init__(self, base):
        self.base = base
        self.sizes = {}

    def region(self, row, field, context):
        ref = row.get(field)
        if not isinstance(ref, dict):
            raise ValueError(f"{context} 缺少 {field} 的原图和区域。")
        path = (self.base / _text(ref, "image", context)).resolve()
        if path not in self.sizes:
            with Image.open(path) as image:
                if image.format not in {"PNG", "JPEG"}:
                    raise ValueError(f"{context} 原图须为 PNG 或 JPEG。")
                self.sizes[path] = image.size
                image.verify()
        bbox = ref.get("bbox")
        if not isinstance(bbox, list) or len(bbox) != 4 or any(type(n) is not int for n in bbox):
            raise ValueError(f"{context} 的 {field}.bbox 须为整数 [x, y, 宽, 高]。")
        x, y, width, height = bbox
        max_width, max_height = self.sizes[path]
        if min(x, y) < 0 or min(width, height) <= 0 or x + width > max_width or y + height > max_height:
            raise ValueError(f"{context} 的 {field}.bbox 超出原图范围。")
        return path, bbox


def validate_coverage(review, base):
    """Match element records to the declared scopes and independent Figma snapshots."""
    state = review.get("review_status")
    partial = state == "部分验收"
    if state not in ("已验收", "已完成", "已验收，未发现明确差异", "部分验收"):
        raise ValueError("须明确填写 review_status，完成逐项验收后再出表。")
    issues = _index(review["issues"], ("id",), "正式问题")
    scopes = _index(review["asset_review"]["scopes"], ("scope",), "验收范围")
    coverage = _index(review.get("coverage"), ("scope", "node_id"), "coverage 逐项覆盖记录")
    evidence = Evidence(base)
    missing = {}
    expected = {}
    cache = {}
    for name, scope in scopes.items():
        if scope["source_status"] == "unavailable":
            expected[name] = None
            continue
        key = (_text(scope, "snapshot", name), _text(scope, "frame_id", name))
        if key not in cache:
            page = json.loads((base / key[0]).read_text(encoding="utf-8"))
            cache[key] = visible_frame_nodes(page, key[1]) | set(find_asset_markers(page, key[1]))
        expected[name] = cache[key]
        omitted = sorted(node for node in cache[key] if (name, node) not in coverage)
        if omitted:
            missing[name] = omitted
    if missing and not partial:
        sample = [f"{name} / {node}" for name, nodes in missing.items() for node in nodes]
        raise ValueError(f"未逐项覆盖 {len(sample)} 个节点（如 {'、'.join(sample[:5])}），不能作为完整验收出表。")
    if missing:
        unverified = review.get("unverified")
        explained = {
            name for reason in unverified if isinstance(reason, str)
            for name, _, detail in [reason.partition("：")] if detail.strip()
        } if isinstance(unverified, list) else set()
        if missing.keys() - explained:
            raise ValueError("部分验收漏项须在 unverified 中按「范围：原因」说明。")
    linked = set()
    compared = set()
    for (scope, node), row in coverage.items():
        context = f"{scope} / {node}"
        if scope not in scopes:
            raise ValueError(f"{context} 不在验收范围内。")
        result = row.get("result")
        if result not in ("通过", "差异", "不适用", "未验收"):
            raise ValueError(f"{context} 缺少有效逐项结论。")
        if expected[scope] is not None and node not in expected[scope] and (
            not node.startswith("actual:") or result != "差异"
        ):
            raise ValueError(f"{context} 不在目标图层树内。研发多出的元素应使用 actual: 开头的 ID。")
        _text(row, "note", context)
        if result == "未验收" and not partial:
            raise ValueError(f"{context} 尚未验收，不能作为完整验收出表。")
        if result in ("通过", "差异"):
            design_path, _ = evidence.region(row, "design", context)
            actual_path, _ = evidence.region(row, "actual", context)
            if design_path == actual_path:
                raise ValueError(f"{context} 设计稿和实际页面不能引用同一原图。")
            compared.add(scope)
        ids = _linked_issue_ids(row, context)
        if result == "差异":
            if not ids or ids - issues.keys():
                raise ValueError(f"{context} 的差异须关联正式问题 ID。")
            linked.update(ids)
        elif ids:
            raise ValueError(f"{context} 的问题 ID 仅用于已确认差异。")
    if missing_ids := issues.keys() - linked:
        raise ValueError(f"正式问题缺少逐项覆盖证据：{'、'.join(sorted(missing_ids))}。")
    if not partial and (uncompared := scopes.keys() - compared):
        raise ValueError(f"验收范围没有实际对照记录：{'、'.join(sorted(uncompared))}。")
    if not issues:
        _text(review, "zero_review", "零差异的独立复核记录")
    return len(coverage)


def validate_candidate_review(review, *, allow_unverified=False):
    """Require an explicit disposition for each automatically detected candidate."""
    findings = _index(review.get("findings", []), ("id",), "自动差异候选")
    decisions = _index(review.get("candidate_review", []), ("candidate_id",), "候选核验记录")
    issues = _index(review.get("issues", []), ("id",), "正式问题")
    missing = findings.keys() - decisions.keys()
    if missing:
        raise ValueError(f"自动差异候选尚未逐项核验：{'、'.join(sorted(missing)[:5])}。")
    extra = decisions.keys() - findings.keys()
    if extra:
        raise ValueError(f"候选核验记录引用了不存在的候选：{'、'.join(sorted(extra)[:5])}。")
    for candidate_id, row in decisions.items():
        context = f"自动差异候选 {candidate_id}"
        result = row.get("result")
        note = _text(row, "note", context)
        ids = _linked_issue_ids(row, context)
        if result == "登记问题":
            if not ids or ids - issues.keys():
                raise ValueError(f"{context} 须关联有效正式问题 ID。")
        elif result == "确认无差异":
            if ids:
                raise ValueError(f"{context} 确认无差异时不能关联问题 ID。")
            if not note:
                raise ValueError(f"{context} 须填写排除依据。")
        elif result == "未验收" and allow_unverified and review.get("review_status") == "部分验收":
            if ids:
                raise ValueError(f"{context} 未验收时不能关联正式问题 ID。")
        else:
            raise ValueError(f"{context} 须登记问题或确认无差异。新版网页和设备流程可在部分验收时明确标为「未验收」。")
    return len(findings)


def _read_original_issues(path):
    try:
        workbook = load_workbook(path, read_only=True, data_only=True)
    except (BadZipFile, InvalidFileException) as error:
        raise ValueError("原验收表必须是可读的 .xlsx 文件。") from error
    try:
        if workbook.sheetnames != ["验收问题"]:
            raise ValueError("请使用原始正式验收表（唯一页签「验收问题」）。")
        rows = workbook.active.iter_rows(min_col=1, max_col=6, values_only=True)
        if workbook.active.max_column != len(FINAL_HEADERS) or list(next(rows, ())) != FINAL_HEADERS:
            raise ValueError("原验收表表头与正式六列不一致。")
        items = {}
        for _, _, description, _, status, _ in rows:
            if description is None and status is None:
                continue
            parts = description.split(maxsplit=1) if isinstance(description, str) else []
            if len(parts) != 2 or status not in OPEN_STATUSES | CLOSED_STATUSES:
                raise ValueError("原验收表的问题描述须保留问题 ID，且验收状态须有效。")
            if parts[0] in items:
                raise ValueError(f"原验收表的问题 ID {parts[0]} 重复。")
            items[parts[0]] = status
        return items
    finally:
        workbook.close()


def build_fix_plan(report_path: Path, baseline_path: Path):
    """List each open issue instance from the canonical workbook and baseline review."""
    original = _read_original_issues(report_path)
    target = {issue: status for issue, status in original.items() if status in OPEN_STATUSES}
    if not target:
        raise ValueError("原验收表没有待修复或修复中的问题。")
    baseline = load_fix_baseline(baseline_path)
    baseline_issues = _index(baseline.get("issues"), ("id",), "修前问题记录")
    baseline_ids = baseline_issues.keys()
    if baseline_ids - original.keys() or target.keys() - baseline_ids:
        raise ValueError("原验收表和修前 review.json 的问题 ID 不一致。")
    asset_review = baseline.get("asset_review")
    scopes = _index(
        asset_review.get("scopes") if isinstance(asset_review, dict) else None,
        ("scope",), "修前范围",
    )
    default_scope = next(iter(scopes)) if len(scopes) == 1 else None
    plan = []
    for row in _rows(baseline.get("coverage"), "修前覆盖记录"):
        if row.get("result") != "差异":
            continue
        scope = row.get("scope") or default_scope
        if not isinstance(scope, str) or scope not in scopes:
            raise ValueError("修前差异缺少有效范围。")
        node = _text(row, "node_id", "修前差异")
        for issue_id in sorted(_linked_issue_ids(row, "修前差异") & target.keys()):
            plan.append((issue_id, target[issue_id], scope, node))
    mapped = {item[0] for item in plan}
    if unmapped := target.keys() - mapped:
        raise ValueError(f"修前记录缺少问题实例：{'、'.join(sorted(unmapped))}。")
    return sorted(set(plan))


def load_fix_baseline(path):
    baseline = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(baseline, dict):
        baseline = baseline.get("next_baseline", baseline)
    if not isinstance(baseline, dict):
        raise ValueError("修前 review.json 须为对象。")
    return baseline


FIX_CHECK_KEY = ("issue_id", "scope", "node_id", "criterion_id")
REGRESSION_REGION = "相邻区域与共用组件"


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def locked_fix_checks(baseline, plan, base):
    """Freeze the original criteria, scope, and before/design regions before repair."""
    issues = _index(baseline["issues"], ("id",), "修前问题记录")
    criteria = {}
    for issue in {item[0] for item in plan}:
        rows = _index(issues[issue].get("repair_criteria"), ("id",), f"{issue} 修前 repair_criteria")
        if not rows:
            raise ValueError(f"{issue} 须逐条补齐原差异的 repair_criteria，再建立复验清单。")
        for criterion_id, row in rows.items():
            context = f"{issue} / {criterion_id}"
            _text(row, "expectation", context)
            kind = row.get("kind")
            if kind == "numeric":
                if (not _finite(row.get("expected")) or not _finite(row.get("tolerance"))
                        or row["tolerance"] < 0):
                    raise ValueError(f"{context} 须锁定有限的设计值与非负容差。")
                _text(row, "unit", context)
                if "measurement_id" in row:
                    _text(row, "measurement_id", context)
            elif kind != "visual":
                raise ValueError(f"{context} 的 kind 须为 numeric 或 visual。")
            if "requires_independent_review" in row and type(row["requires_independent_review"]) is not bool:
                raise ValueError(f"{context} 的独立复核标记须为布尔值。")
        criteria[issue] = rows
    instances = {}
    for row in baseline["coverage"]:
        if row.get("result") == "差异":
            for issue in _linked_issue_ids(row, "修前差异"):
                instances[(issue, row["scope"], row["node_id"])] = row
    references = Evidence(base)
    fingerprints = {}
    result = []
    for issue, _, scope, node in plan:
        instance = instances[(issue, scope, node)]
        captured = {}
        for field, role in (("design", "design"), ("actual", "before")):
            path, bbox = references.region(instance, field, f"{issue} / {scope} / {node}")
            if path not in fingerprints:
                fingerprints[path] = hashlib.sha256(path.read_bytes()).hexdigest()
            captured[role] = {"image": str(path), "bbox": bbox, "sha256": fingerprints[path]}
        if captured["design"]["image"] == captured["before"]["image"]:
            raise ValueError(f"{issue} 的修前设计和实际须引用不同原图。")
        for criterion_id, criterion in criteria[issue].items():
            result.append({"issue_id": issue, "scope": scope, "node_id": node, "criterion_id": criterion_id,
                           "criterion": criterion, **captured})
    return result


def _same_region(before, after):
    if before[1][2:] != after[1][2:]:
        return False
    def pixels(region):
        path, (x, y, w, h) = region
        with Image.open(path) as image:
            return image.convert("RGB").crop((x, y, x + w, y + h)).tobytes()
    return pixels(before) == pixels(after)


def _check_criterion(result, requirement, evidence, context, hashes):
    def verify_reference(role):
        locked = requirement[role]
        path, box = evidence.region(requirement, role, context)
        if path not in hashes:
            hashes[path] = hashlib.sha256(path.read_bytes()).hexdigest()
        if hashes[path] != locked["sha256"]:
            raise ValueError(f"{context} 的修前设计或运行原图已变化。")
        return path, box

    before = verify_reference("before")
    design = verify_reference("design")
    current_design, current_box = evidence.region(result, "design", context)
    if current_design not in hashes:
        hashes[current_design] = hashlib.sha256(current_design.read_bytes()).hexdigest()
    if current_box != design[1] or hashes[current_design] != hashes[design[0]]:
        raise ValueError(f"{context} 须引用锁定的同一设计区域。")
    after = evidence.region(result, "after", context)
    if after[0] in {design[0], current_design, before[0]}:
        raise ValueError(f"{context} 须引用修后实际运行原图。")
    criterion = requirement["criterion"]
    if criterion["kind"] == "numeric":
        observed = result.get("observed")
        if not _finite(observed):
            raise ValueError(f"{context} 缺少有效的修后实测值 observed。")
        if not criterion.get("measurement_id"):
            evidence.region(result, "measurement_evidence", context)
        if result["result"] == "通过" and abs(observed - criterion["expected"]) > criterion["tolerance"]:
            raise ValueError(f"{context} 修后实测仍超过锁定容差，不能标为通过。")
    elif result["result"] == "通过" and _same_region(before, after):
        raise ValueError(f"{context} 修后区域与修前截图像素相同，不能标为通过。")
    if result["result"] == "通过" and criterion.get("requires_independent_review"):
        confirmation = result.get("independent_review")
        if not isinstance(confirmation, dict):
            raise ValueError(f"{context} 缺少独立复核结论，不能标为通过。")
        _text(confirmation, "reviewer", f"{context} 的独立复核")
        _text(confirmation, "note", f"{context} 的独立复核")
    return after


def validate_fix(review, base: Path, *, complete=True):
    """Verify each original open issue instance and three-way checks on affected regions."""
    fix = review.get("fix")
    if not isinstance(fix, dict):
        raise ValueError("缺少 fix 修复复验记录。")
    original = _read_original_issues(base / _text(fix, "baseline_report", "fix"))
    target = {issue for issue, status in original.items() if status in OPEN_STATUSES}
    if not target:
        raise ValueError("原验收表没有待修复或修复中的问题。")
    path = base / _text(fix, "baseline_review", "fix")
    baseline = load_fix_baseline(path)
    baseline_ids = _index(baseline.get("issues"), ("id",), "修前问题记录").keys()
    if baseline_ids - original.keys() or target - baseline_ids:
        raise ValueError("原验收表和修前 review.json 的问题 ID 不一致。")
    assets = baseline.get("asset_review")
    before_scopes = _index(assets.get("scopes") if isinstance(assets, dict) else None, ("scope",), "修前范围")
    default_scope = next(iter(before_scopes)) if len(before_scopes) == 1 else None
    locked = _index(baseline.get("locked_fix_checks"), FIX_CHECK_KEY, "修前锁定的逐差异复验清单")
    expected = locked.keys()
    expected_instances = set()
    before_images = {}
    for row in _rows(baseline.get("coverage"), "修前覆盖记录"):
        scope = row.get("scope") or default_scope
        actual = row.get("actual")
        if isinstance(scope, str) and scope in before_scopes and isinstance(actual, dict):
            before_images.setdefault(scope, set()).add(
                (path.parent / _text(actual, "image", scope)).resolve()
            )
        if row.get("result") == "差异":
            ids = _linked_issue_ids(row, "修前差异") & target
            if not ids:
                continue
            if not isinstance(scope, str) or scope not in before_scopes:
                raise ValueError("修前差异缺少有效范围。")
            node = _text(row, "node_id", "修前差异")
            expected_instances.update((issue_id, scope, node) for issue_id in ids)
    if unmapped := target - {key[0] for key in expected_instances}:
        raise ValueError(f"修前记录缺少问题实例：{'、'.join(sorted(unmapped))}。")
    if expected_instances != {key[:3] for key in expected}:
        raise ValueError("锁定的修复清单与原表的问题实例不一致，请重新执行 fix-plan。")
    checks = _index(fix.get("checks"), FIX_CHECK_KEY, "修复复验 checks")
    if extra := checks.keys() - expected:
        raise ValueError(f"修复记录含原表或修前覆盖中不存在的实例：{sorted(extra)[0]}。")
    issues = _index(review.get("issues"), ("id",), "本轮问题记录")
    evidence = Evidence(base)
    hashes = {}
    passed = set()
    failed_scopes = set()
    regressions = _index(fix.get("regressions"), ("scope", "region"), "回归检查 regressions")
    for (scope, region), row in regressions.items():
        context = f"{scope} / {region} 回归检查"
        if scope not in before_scopes:
            raise ValueError(f"{context} 超出修前范围。")
        result = row.get("result")
        _text(row, "note", context)
        if result not in ("无新增或加重", "新增或加重", "未复验"):
            raise ValueError(f"{context} 缺少有效结论。")
        if result != "未复验":
            if row["note"].strip() == "尚未复验":
                raise ValueError(f"{context} 须填写实际复核结论。")
            sources = [evidence.region(row, role, context)[0] for role in ("design", "before", "after")]
            if len(set(sources)) != 3 or sources[2] in before_images.get(scope, ()):
                raise ValueError(f"{context} 须分别引用设计稿、修前和修后原图。")
            if sources[1] not in before_images.get(scope, ()):
                raise ValueError(f"{context} 须引用该范围原有效的修前截图。")
        if result != "无新增或加重":
            failed_scopes.add(scope)
        if result == "新增或加重":
            issue_id = _text(row, "issue_id", context)
            if issue_id not in issues or (issues[issue_id].get("status") or "待修复") not in OPEN_STATUSES:
                raise ValueError(f"{context} 发现的退步须关联尚未关闭的问题。")

    for key, row in checks.items():
        issue, scope, node, criterion = key
        context = f"{issue} / {scope} / {node} / {criterion}"
        result = row.get("result")
        _text(row, "note", context)
        if row.get("criterion") != locked[key]["criterion"]:
            raise ValueError(f"{context} 的原始验收条件已被修改。")
        if result not in ("通过", "仍有差异", "未复验", "待独立复核"):
            raise ValueError(f"{context} 缺少有效复验结论。")
        if result in ("通过", "仍有差异"):
            if row["note"].strip() == "尚未复验":
                raise ValueError(f"{context} 须填写逐项复核结论。")
            after_path, after_box = _check_criterion(row, locked[key], evidence, context, hashes)
            if after_path in before_images.get(scope, ()):
                raise ValueError(f"{context} 须引用修后实际运行原图。")
            criterion_spec = locked[key]["criterion"]
            if measurement_id := criterion_spec.get("measurement_id"):
                measurements = [item for item in review.get("web_measurements", [])
                                if item.get("id") == measurement_id]
                if (not baseline.get("web_review_origin") or not review.get("web_review_origin")
                        or len(measurements) != 1 or measurements[0].get("actual") != row["observed"]
                        or measurements[0].get("unit") != criterion_spec["unit"]
                        or measurements[0].get("expected") != criterion_spec["expected"]
                        or (result == "通过" and measurements[0].get("status") != "容差内")):
                    raise ValueError(f"{context} 与本轮采集的同项实测记录不一致。")
                measured_path, (x, y, w, h) = evidence.region(measurements[0], "actual_evidence", context)
                left, top, width, height = after_box
                if (measured_path != after_path or x < left or y < top
                        or x + w > left + width or y + h > top + height):
                    raise ValueError(f"{context} 实测区域须落在该项修后证据范围内。")
        if result == "通过":
            passed.add(key)
    unchecked_scopes = {key[1] for key in expected if (key[1], REGRESSION_REGION) not in regressions}
    blocked_scopes = failed_scopes | unchecked_scopes
    unfinished = (expected - passed) | {key for key in expected if key[1] in blocked_scopes}
    pending = {key[0] for key in unfinished}
    for row in _rows(review.get("coverage", []), "修后覆盖记录"):
        if row.get("result") == "差异":
            pending.update(_linked_issue_ids(row, "修后差异") & target)
    for issue_id, row in issues.items():
        if row.get("status") == "已修复" and original.get(issue_id) != "已修复" and (
            issue_id not in target or issue_id in pending
        ):
            raise ValueError(f"{issue_id} 缺少通过的修复或回归证据，不能标为「已修复」。")
    if (complete or review.get("review_status") != "部分验收") and (pending or blocked_scopes):
        details = [" / ".join(key) for key in sorted(unfinished)]
        details += sorted(blocked_scopes)
        details += sorted(pending - {key[0] for key in unfinished})
        raise ValueError(f"仍有问题实例或回归范围未通过：{'、'.join(details)}。")
    return len(target), len(expected), len(regressions), target - pending
