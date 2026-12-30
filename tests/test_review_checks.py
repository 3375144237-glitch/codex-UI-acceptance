import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook, load_workbook
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ui_review
from ui_review import FINAL_HEADERS, export_final_report, main, prepare_fix_review, sync_fix_report
from review_checks import build_fix_plan, validate_candidate_review, validate_fix


class ReviewChecksTests(unittest.TestCase):
    scope = "首页 / 默认态 / iPhone"

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "review.json"
        for name, color in (("design", "white"), ("before", "gray"), ("after", "white")):
            Image.new("RGB", (30, 30), color).save(self.root / f"{name}.png")
        tree = {"id": "page", "type": "CANVAS", "children": [{
            "id": "frame", "type": "FRAME",
            "absoluteBoundingBox": {"x": 0, "y": 0, "width": 30, "height": 30},
            "children": [{"id": node, "type": "TEXT"} for node in ("text-1", "text-2", "neighbor")],
        }]}
        (self.root / "page.json").write_text(json.dumps(tree), encoding="utf-8")
        self.review = {
            "review_status": "已验收",
            "asset_review": {"scopes": [{"scope": self.scope, "source_status": "scanned",
                "snapshot": "page.json", "frame_id": "frame", "checks": []}]},
            "issues": [self.issue("P-01")],
            "coverage": [self.item(node, "P-01" if node.startswith("text") else None)
                         for node in ("frame", "text-1", "text-2", "neighbor")],
        }

    @staticmethod
    def ref(name):
        return {"image": f"{name}.png", "bbox": [0, 0, 12, 9]}

    @staticmethod
    def issue(issue_id):
        return {"id": issue_id, "description": "字号有差异", "priority": "P1",
                "device": "IOS", "evidence": "before.png",
                "repair_criteria": [{"id": "size", "kind": "visual", "expectation": "字号外观与设计一致"}]}

    def item(self, node, issue=None):
        row = {"scope": self.scope, "node_id": node, "result": "差异" if issue else "通过",
               "note": "已看原图并核对字形与边界", "design": self.ref("design"), "actual": self.ref("before")}
        return dict(row, issue_id=issue) if issue else row

    def save(self):
        self.path.write_text(json.dumps(self.review), encoding="utf-8")

    def test_missing_node_or_default_pass_without_evidence_blocks_export(self):
        omitted = self.review["coverage"].pop()
        self.save()
        with self.assertRaisesRegex(ValueError, "未逐项覆盖.*neighbor"):
            export_final_report(self.path)
        self.review["coverage"].append(omitted)
        omitted.pop("actual")
        self.save()
        with self.assertRaisesRegex(ValueError, "neighbor.*actual"):
            export_final_report(self.path)
        omitted["actual"] = dict(self.ref("before"), bbox=[28, 1, 12, 9])
        self.save()
        with self.assertRaisesRegex(ValueError, "超出原图范围"):
            export_final_report(self.path)

    def test_partial_export_keeps_confirmed_issue_in_one_sheet(self):
        self.review["review_status"] = "部分验收"
        self.review["coverage"].pop()
        self.save()
        with self.assertRaisesRegex(ValueError, "unverified"):
            export_final_report(self.path)
        self.review["unverified"] = [f"{self.scope}：邻近文字被遮挡"]
        self.save()
        sheet = load_workbook(export_final_report(self.path))
        self.assertEqual(sheet.sheetnames, ["验收问题"])
        self.assertEqual(sheet.active["C2"].value, "P-01 字号有差异")
        sheet.close()

    def test_missing_second_state_is_checked_separately(self):
        self.review["asset_review"]["scopes"].append(dict(
            self.review["asset_review"]["scopes"][0], scope="首页 / 展开态 / iPhone"
        ))
        self.save()
        with self.assertRaisesRegex(ValueError, "未逐项覆盖.*展开态"):
            export_final_report(self.path)

    def test_empty_result_needs_independent_recheck(self):
        self.review["issues"] = []
        self.review["coverage"] = [self.item(row["node_id"]) for row in self.review["coverage"]]
        self.save()
        with self.assertRaisesRegex(ValueError, "zero_review"):
            export_final_report(self.path)

    def test_candidate_dispositions_need_a_real_issue_or_an_exclusion_reason(self):
        review = {"findings": [{"id": "pixel"}], "issues": [self.issue("P-01")]}
        for decision in (
            {"candidate_id": "pixel", "result": "确认无差异", "note": ""},
            {"candidate_id": "pixel", "result": "登记问题", "note": "有差异", "issue_id": "missing"},
            {"candidate_id": "pixel", "result": "待确认", "note": "待处理"},
        ):
            with self.subTest(decision=decision), self.assertRaises(ValueError):
                validate_candidate_review(dict(review, candidate_review=[decision]))
        self.assertEqual(validate_candidate_review(dict(review, candidate_review=[{
            "candidate_id": "pixel", "result": "登记问题", "note": "已确认字形不同", "issue_id": "P-01",
        }])), 1)

    def test_same_element_can_link_two_differences(self):
        self.review["issues"].append(self.issue("P-02"))
        row = self.review["coverage"][1]
        row.pop("issue_id")
        row["issue_ids"] = ["P-01", "P-02"]
        self.save()
        workbook = load_workbook(export_final_report(self.path))
        self.assertEqual(workbook.active.max_row, 3)
        workbook.close()

    def prepare_fix(self, edit_sheet=None):
        self.save()
        report = export_final_report(self.path)
        baseline = self.root / "baseline.json"
        self.path.rename(baseline)
        if edit_sheet:
            workbook = load_workbook(report)
            edit_sheet(workbook.active)
            workbook.save(report)
            workbook.close()
        ticket = self.root / "fix-ticket.json"
        prepare_fix_review(report, baseline, ticket)
        self.review["issues"] = []
        self.review["coverage"] = [dict(self.item(row["node_id"]), actual=self.ref("after"))
                                   for row in self.review["coverage"]]
        self.review["zero_review"] = "修后重新对照设计稿与页面双向复核"
        fix = json.loads(ticket.read_text())["fix"]
        for row in fix["checks"]:
            if row["issue_id"] == "P-01":
                row.update(result="通过", note="新构建字形已与设计一致", after=self.ref("after"))
        fix["regressions"][0].update(result="无新增或加重", note="背景和相邻元素与原稿一致",
                                     design=self.ref("design"), before=self.ref("before"), after=self.ref("after"))
        self.review["fix"] = fix
        return fix

    def test_check_fix_reads_original_table_and_verifies_both_instances(self):
        fix = self.prepare_fix(lambda sheet: setattr(sheet["F2"], "value", "保留的人工备注"))
        last = fix["checks"].pop()
        with self.assertRaisesRegex(ValueError, "text-2"):
            validate_fix(self.review, self.root)
        fix["checks"].append(last)
        self.save()
        backup = Path(fix["baseline_report"])
        backup_bytes = backup.read_bytes()
        self.assertEqual(main(["check-fix", "--review", str(self.path)]), 0)
        report = load_workbook(self.root / "验收问题.xlsx")
        self.assertEqual(report.active["E2"].value, "已修复")
        self.assertEqual(report.active["F2"].value, "保留的人工备注")
        self.assertEqual(len(report.active._images), 1)
        report.close()
        self.assertEqual(backup.read_bytes(), backup_bytes)

    def test_incomplete_fix_is_blocked_without_changing_original_workbook(self):
        fix = self.prepare_fix()
        fix["checks"].pop()
        self.save()
        report = self.root / "验收问题.xlsx"
        original_bytes = report.read_bytes()
        self.assertEqual(main(["check-fix", "--review", str(self.path)]), 2)
        self.assertEqual(report.read_bytes(), original_bytes)

    def test_fix_plan_lists_every_open_issue_instance(self):
        fix = self.prepare_fix()
        plan = build_fix_plan(self.root / fix["baseline_report"], self.root / fix["baseline_review"])
        self.assertEqual(plan, [
            ("P-01", "待修复", self.scope, "text-1"),
            ("P-01", "待修复", self.scope, "text-2"),
        ])

    def test_later_round_keeps_closed_history_outside_current_baseline(self):
        fix = self.prepare_fix(lambda sheet: sheet.append(["IOS", None, "P-OLD 历史问题", "P1", "已修复", None]))
        report_path = Path(fix["report"])
        plan = build_fix_plan(report_path, Path(fix["baseline_review"]))
        self.assertEqual(len(plan), 2)
        self.save()
        self.assertEqual(main(["check-fix", "--review", str(self.path)]), 0)
        workbook = load_workbook(report_path)
        self.assertEqual(workbook.active["C3"].value, "P-OLD 历史问题")
        self.assertEqual(workbook.active["E3"].value, "已修复")
        workbook.close()

    def test_partial_sync_keeps_open_issue_and_appends_new_regression(self):
        fix = self.prepare_fix()
        fix["regressions"][0].update(result="新增或加重", issue_id="P-02")
        self.review["issues"] = [self.issue("P-02")]
        self.review["review_status"] = "部分验收"
        self.save()
        self.assertEqual(main(["check-fix", "--review", str(self.path)]), 2)
        report = load_workbook(self.root / "验收问题.xlsx")
        self.assertEqual(report.active.max_row, 3)
        self.assertEqual(report.active["C3"].value, "P-02 字号有差异")
        self.assertEqual(report.active["E2"].value, "待修复")
        self.assertEqual(report.active["E3"].value, "待修复")
        self.assertEqual(len(report.active._images), 2)
        report.close()

    def test_partial_fix_closes_only_passing_ids_and_preserves_unchecked_status(self):
        self.review["issues"].append(dict(self.issue("P-02"), status="修复中"))
        self.review["coverage"][-1] = self.item("neighbor", "P-02")
        self.prepare_fix()
        self.review["review_status"] = "部分验收"
        self.save()
        original, fixed, pending, added = sync_fix_report(self.path)
        self.assertEqual((fixed, pending, added), (1, 1, 0))
        workbook = load_workbook(original)
        try:
            self.assertEqual([row[2:5:2] for row in workbook.active.iter_rows(min_row=2, values_only=True)],
                             [("P-01 字号有差异", "已修复"), ("P-02 字号有差异", "修复中")])
        finally:
            workbook.close()

    def test_fix_plan_initializes_all_instances_without_default_passes(self):
        fix = self.prepare_fix()
        draft_path = self.root / "round-1" / "review.json"
        self.assertEqual(main(["fix-plan", "--report", fix["report"],
                               "--baseline-review", str(self.root / "baseline.json"),
                               "--out", str(draft_path)]), 0)
        draft = json.loads(draft_path.read_text())
        self.assertEqual(len(draft["fix"]["checks"]), 2)
        self.assertTrue(all(row["result"] == "未复验" for row in draft["fix"]["checks"]))
        backup = Path(draft["fix"]["baseline_report"])
        self.assertTrue(backup.is_file())
        self.assertEqual(backup.parent, draft_path.parent.resolve() / "internal")
        self.assertFalse(list(draft_path.parent.glob("*.xlsx")))
        self.assertEqual(main(["check-fix", "--review", str(draft_path)]), 2)
        report = load_workbook(self.root / "验收问题.xlsx")
        self.assertEqual(report.active["E2"].value, "待修复")
        report.close()

    def test_repeated_sync_is_safe_and_keeps_images(self):
        self.prepare_fix()
        self.save()
        self.assertEqual(main(["check-fix", "--review", str(self.path)]), 0)
        self.assertEqual(main(["check-fix", "--review", str(self.path)]), 0)
        report = load_workbook(self.root / "验收问题.xlsx")
        self.assertEqual(report.active.max_row, 2)
        self.assertEqual(len(report.active._images), 1)
        report.close()

    def test_confirmed_current_difference_cannot_be_closed_by_a_passing_check(self):
        self.prepare_fix()
        self.review["coverage"][1] = dict(self.item("text-1", "P-01"), actual=self.ref("after"))
        with self.assertRaisesRegex(ValueError, "未通过"):
            validate_fix(self.review, self.root)

    def test_reappearing_fixed_problem_is_reopened_in_the_same_row(self):
        fix = self.prepare_fix(lambda sheet: sheet.append(["IOS", None, "P-OLD 历史问题", "P1", "已修复", None]))
        report_path = Path(fix["report"])
        fix["regressions"][0].update(result="新增或加重", issue_id="P-OLD")
        self.review["issues"] = [self.issue("P-OLD")]
        self.review["review_status"] = "部分验收"
        self.save()
        self.assertEqual(main(["check-fix", "--review", str(self.path)]), 2)
        workbook = load_workbook(report_path)
        self.assertEqual(workbook.active.max_row, 3)
        self.assertEqual(workbook.active["E3"].value, "待修复")
        workbook.close()

    def test_next_round_includes_unfixed_instances_and_new_problem(self):
        fix = self.prepare_fix()
        fix["regressions"][0].update(result="新增或加重", issue_id="P-02")
        self.review["issues"] = [self.issue("P-02")]
        self.review["review_status"] = "部分验收"
        self.save()
        self.assertEqual(main(["check-fix", "--review", str(self.path)]), 2)
        report_path = self.root / "验收问题.xlsx"
        next_path = self.root / "round-2" / "review.json"
        self.assertEqual(prepare_fix_review(report_path, self.path, next_path), 3)
        draft = json.loads(next_path.read_text())
        self.assertEqual({row["issue_id"] for row in draft["fix"]["checks"]}, {"P-01", "P-02"})
        Image.new("RGB", (30, 30), "ivory").save(self.root / "after-2.png")
        after = {"image": str(self.root / "after-2.png"), "bbox": [0, 0, 12, 9]}
        for row in draft["fix"]["checks"]:
            row.update(result="通过", note="本轮实际运行已与设计一致", after=after)
        draft["fix"]["regressions"][0].update(
            result="无新增或加重", note="已对照设计、修前与本轮截图",
            design={"image": str(self.root / "design.png"), "bbox": [0, 0, 12, 9]},
            before={"image": str(self.root / "after.png"), "bbox": [0, 0, 12, 9]}, after=after)
        next_path.write_text(json.dumps(draft))
        # The known IDs can close while the run still declares only partial coverage.
        self.assertEqual(main(["check-fix", "--review", str(next_path)]), 2)
        report = load_workbook(report_path)
        self.assertEqual([report.active[f"E{row}"].value for row in (2, 3)], ["已修复", "已修复"])
        report.close()
        completed_bytes = report_path.read_bytes()
        self.assertEqual(main(["check-fix", "--review", str(self.path)]), 2)
        self.assertEqual(report_path.read_bytes(), completed_bytes)

    def test_four_checks_for_two_differences_across_ios_and_android(self):
        second_scope = "首页 / 默认态 / 安卓"
        self.review["asset_review"]["scopes"].append(dict(self.review["asset_review"]["scopes"][0], scope=second_scope))
        self.review["coverage"] = [dict(row, scope=second_scope if row["node_id"] == "text-2" else self.scope)
                                   for row in self.review["coverage"]]
        self.review["review_status"] = "部分验收"
        self.review["unverified"] = [f"{self.scope}：其余节点待验", f"{second_scope}：其余节点待验"]
        self.review["issues"][0]["repair_criteria"].append(
            {"id": "weight", "kind": "visual", "expectation": "字重外观与设计一致"})
        fix = self.prepare_fix()
        self.assertEqual(len(fix["checks"]), 4)
        fix["regressions"][1].update(fix["regressions"][0], scope=second_scope)
        omitted = next(row for row in fix["checks"] if row["scope"] == second_scope and row["criterion_id"] == "weight")
        fix["checks"].remove(omitted)
        self.review["review_status"] = "部分验收"
        self.save()
        report, fixed, pending, _ = sync_fix_report(self.path)
        self.assertEqual((fixed, pending), (0, 1))
        outcome = json.loads(self.path.read_text())["fix_outcome"]
        self.assertEqual(outcome["pending_ids"], ["P-01"])
        self.assertEqual(outcome["progress"], {"P-01": {"passed": 3, "total": 4}})
        self.assertEqual(outcome["waiting"], [{"issue_id": "P-01", "scope": second_scope, "node_id": "text-2",
                                               "criterion_id": "weight", "result": "未复验"}])
        self.assertEqual(ui_review._read_original_issues(report), {"P-01": "待修复"})
        fix["checks"].append(omitted)
        self.save()
        _, fixed, pending, _ = sync_fix_report(self.path)
        self.assertEqual((fixed, pending), (1, 0))
        self.assertEqual(ui_review._read_original_issues(report), {"P-01": "已修复"})
        self.review = json.loads(self.path.read_text())
        self.review["fix"]["checks"][-1].update(result="仍有差异", note="安卓字重仍比设计粗")
        self.save()
        _, fixed, pending, _ = sync_fix_report(self.path)
        self.assertEqual((fixed, pending), (0, 1))
        self.assertEqual(ui_review._read_original_issues(report), {"P-01": "待修复"})

    def test_numeric_check_needs_actual_value_proof_and_locked_tolerance(self):
        criterion = {"id": "size", "kind": "numeric", "expectation": "字号为设计值",
                     "expected": 16, "tolerance": 0.5, "unit": "CSS px"}
        self.review["issues"][0]["repair_criteria"] = [criterion]
        fix = self.prepare_fix()
        with self.assertRaisesRegex(ValueError, "修后实测值"):
            validate_fix(self.review, self.root)
        for row in fix["checks"]:
            row.update(observed=15, measurement_evidence=self.ref("after"))
        with self.assertRaisesRegex(ValueError, "超过锁定容差"):
            validate_fix(self.review, self.root)
        fix["checks"][0]["criterion"]["tolerance"] = 2
        with self.assertRaisesRegex(ValueError, "验收条件已被修改"):
            validate_fix(self.review, self.root)
        fix["checks"][0]["criterion"]["tolerance"] = 0.5
        for row in fix["checks"]:
            row["observed"] = 16.5
        self.save()
        self.assertEqual(sync_fix_report(self.path)[1:3], (1, 0))

    def test_report_will_not_close_a_disputed_visual_without_independent_review(self):
        self.review["issues"][0]["repair_criteria"][0]["requires_independent_review"] = True
        fix = self.prepare_fix()
        with self.assertRaisesRegex(ValueError, "缺少独立复核"):
            validate_fix(self.review, self.root)
        self.review["review_status"] = "部分验收"
        for row in fix["checks"]:
            row.update(result="待独立复核", note="粗细边界仍需复查")
        self.save()
        self.assertEqual(sync_fix_report(self.path)[1:3], (0, 1))
        for row in fix["checks"]:
            row.update(result="通过", note="字形已对齐",
                       independent_review={"reviewer": "复核人", "note": "已独立对比两张局部原图"})
        self.save()
        self.assertEqual(sync_fix_report(self.path)[1:3], (1, 0))

    def test_plan_rejects_legacy_missing_criteria(self):
        self.save()
        report = export_final_report(self.path)
        self.review["issues"][0].pop("repair_criteria")
        self.save()
        with self.assertRaisesRegex(ValueError, "repair_criteria"):
            prepare_fix_review(report, self.path, self.root / "repair" / "review.json")

    def test_recomputed_baseline_hash_in_editable_review_does_not_replace_locked_plan(self):
        fix = self.prepare_fix()
        path = Path(fix["baseline_review"])
        data = json.loads(path.read_text())
        data["locked_fix_checks"].pop()
        path.write_text(json.dumps(data))
        fix["baseline_review_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        self.save()
        with self.assertRaisesRegex(ValueError, "锁定记录"):
            sync_fix_report(self.path)

    def test_visually_unchanged_copy_and_replaced_before_image_do_not_pass(self):
        fix = self.prepare_fix()
        (self.root / "after.png").write_bytes((self.root / "before.png").read_bytes())
        with self.assertRaisesRegex(ValueError, "像素相同"):
            validate_fix(self.review, self.root)
        Image.new("RGB", (30, 30), "black").save(self.root / "before.png")
        with self.assertRaisesRegex(ValueError, "原图已变化"):
            validate_fix(self.review, self.root)

    def test_original_id_missing_from_baseline_mapping_blocks_fix(self):
        fix = self.prepare_fix()
        baseline = Path(fix["baseline_review"])
        data = json.loads(baseline.read_text())
        data["issues"] = []
        baseline.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "问题 ID 不一致"):
            validate_fix(self.review, self.root)

    def test_fix_never_falls_back_to_backup_or_another_destination(self):
        fix = self.prepare_fix()
        original = Path(fix["report"])
        backup = Path(fix["baseline_report"])
        report_bytes = original.read_bytes()
        for target, message in [(None, "缺少原表绑定"), (str(backup), "只能写回")]:
            with self.subTest(target=target):
                if target is None:
                    fix.pop("report")
                else:
                    fix["report"] = target
                self.save()
                with self.assertRaisesRegex(ValueError, message):
                    sync_fix_report(self.path)
        fix["report"] = str(original)
        self.save()
        original.unlink()
        with self.assertRaisesRegex(ValueError, "原验收表缺失"):
            sync_fix_report(self.path)
        self.assertEqual(backup.read_bytes(), report_bytes)
        self.assertFalse(original.exists())

    def test_fix_plan_rejects_other_copy_and_replaced_workbook(self):
        fix = self.prepare_fix()
        original = Path(fix["report"])
        before = self.root / "baseline.json"
        copy = self.root / "另存副本.xlsx"
        copy.write_bytes(original.read_bytes())
        target = self.root / "round-2" / "review.json"
        with self.assertRaisesRegex(ValueError, "只能使用.*原表"):
            prepare_fix_review(copy, before, target)
        workbook = load_workbook(original)
        del workbook.custom_doc_props[ui_review.REPORT_ID_PROPERTY]
        workbook.save(original)
        workbook.close()
        with self.assertRaisesRegex(ValueError, "身份与批次登记不符"):
            prepare_fix_review(original, before, target)
        self.assertFalse(target.exists())

    def test_fix_plan_can_register_existing_legacy_workbook_without_touching_it(self):
        self.save()
        report = self.root / ui_review.FINAL_FILENAME
        workbook = Workbook()
        workbook.active.title = "验收问题"
        workbook.active.append(FINAL_HEADERS)
        workbook.active.append(["IOS", None, "P-01 字号有差异", "P1", "待修复", None])
        workbook.save(report)
        workbook.close()
        original = report.read_bytes()
        ticket = self.root / "round-1" / "review.json"
        self.assertEqual(prepare_fix_review(report, self.path, ticket), 2)
        self.assertEqual(report.read_bytes(), original)
        with self.assertRaisesRegex(ValueError, "登记已存在"):
            export_final_report(self.path, self.root / "第二份.xlsx")

    def test_failed_readback_does_not_publish_repair_success(self):
        fix = self.prepare_fix()
        self.save()
        original = Path(fix["report"])
        report_bytes, record_bytes = original.read_bytes(), self.path.read_bytes()
        read_issues = ui_review._read_original_issues

        def read_with_failed_verification(path):
            issues = read_issues(path)
            if path == original:
                self.assertEqual(issues, {"P-01": "已修复"})
                return {"P-01": "待修复"}
            return issues

        with patch.object(ui_review, "_read_original_issues", side_effect=read_with_failed_verification):
            with self.assertRaisesRegex(ValueError, "回读校验失败"):
                sync_fix_report(self.path)
        self.assertEqual(original.read_bytes(), report_bytes)
        self.assertEqual(self.path.read_bytes(), record_bytes)

    def test_code_written_without_repair_or_with_stale_capture_cannot_close(self):
        fix = self.prepare_fix()
        fix["checks"][0]["after"] = self.ref("before")
        with self.assertRaisesRegex(ValueError, "修后实际运行"):
            validate_fix(self.review, self.root)
        fix["checks"][0]["after"] = self.ref("after")
        fix["checks"][0]["result"] = "仍有差异"
        self.review["issues"] = [dict(self.issue("P-01"), status="已修复")]
        with self.assertRaisesRegex(ValueError, "不能标为"):
            validate_fix(self.review, self.root, complete=False)

    def test_regression_blocks_completion_and_partial_sync_uses_original_table(self):
        fix = self.prepare_fix()
        regression = fix["regressions"][0]
        fix["regressions"] = []
        with self.assertRaisesRegex(ValueError, "回归范围"):
            validate_fix(self.review, self.root)
        fix["regressions"] = [dict(regression, result="新增或加重", issue_id="P-02")]
        self.review["issues"] = [self.issue("P-02")]
        self.review["review_status"] = "部分验收"
        self.review["coverage"][-1] = dict(self.item("neighbor", "P-02"), actual=self.ref("after"))
        with self.assertRaisesRegex(ValueError, "回归范围"):
            validate_fix(self.review, self.root)
        self.save()
        with self.assertRaisesRegex(ValueError, "check-fix"):
            export_final_report(self.path, self.root / "r2.xlsx")
        self.assertEqual(main(["check-fix", "--review", str(self.path)]), 2)
        self.assertFalse((self.root / "r2.xlsx").exists())
        workbook = load_workbook(self.root / "验收问题.xlsx")
        self.assertEqual(workbook.active["E2"].value, "待修复")
        workbook.close()
