import json
import sys
import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook, load_workbook
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from ui_review import FINAL_HEADERS, export_final_report, main, prepare_fix_review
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
                "device": "IOS", "evidence": "before.png"}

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

    def prepare_fix(self):
        self.save()
        baseline = export_final_report(self.path)
        self.path.rename(self.root / "baseline.json")
        self.review["issues"] = []
        self.review["coverage"] = [dict(self.item(row["node_id"]), actual=self.ref("after"))
                                   for row in self.review["coverage"]]
        self.review["zero_review"] = "修后重新对照设计稿与页面双向复核"
        self.review["fix"] = {
            "baseline_report": baseline.name, "baseline_review": "baseline.json",
            "checks": [{"issue_id": "P-01", "scope": self.scope, "node_id": node, "result": "通过",
                        "note": "新构建字形已与设计一致", "design": self.ref("design"), "after": self.ref("after")}
                       for node in ("text-1", "text-2")],
            "regressions": [{"scope": self.scope, "region": "共用组件与相邻区域", "result": "无新增或加重",
                             "note": "背景和相邻元素与原稿一致", "design": self.ref("design"),
                             "before": self.ref("before"), "after": self.ref("after")}],
        }
        return self.review["fix"]

    def test_check_fix_reads_original_table_and_verifies_both_instances(self):
        fix = self.prepare_fix()
        fix["checks"].pop()
        with self.assertRaisesRegex(ValueError, "text-2"):
            validate_fix(self.review, self.root)
        fix["checks"].append({"issue_id": "P-01", "scope": self.scope, "node_id": "text-2",
                              "result": "通过", "note": "新构建字形已与设计一致",
                              "design": self.ref("design"), "after": self.ref("after")})
        report = load_workbook(self.root / "验收问题.xlsx")
        report.active["F2"] = "保留的人工备注"
        report.save(self.root / "验收问题.xlsx")
        report.close()
        self.save()
        self.assertEqual(main(["check-fix", "--review", str(self.path)]), 0)
        report = load_workbook(self.root / "验收问题.xlsx")
        self.assertEqual(report.active["E2"].value, "已修复")
        self.assertEqual(report.active["F2"].value, "保留的人工备注")
        self.assertEqual(len(report.active._images), 1)
        report.close()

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
        fix = self.prepare_fix()
        report_path = self.root / fix["baseline_report"]
        workbook = load_workbook(report_path)
        workbook.active.append(["IOS", None, "P-OLD 历史问题", "P1", "已修复", None])
        workbook.save(report_path)
        workbook.close()
        plan = build_fix_plan(report_path, self.root / fix["baseline_review"])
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

    def test_fix_plan_initializes_all_instances_without_default_passes(self):
        fix = self.prepare_fix()
        draft_path = self.root / "round-1" / "review.json"
        self.assertEqual(main(["fix-plan", "--report", str(self.root / fix["baseline_report"]),
                               "--baseline-review", str(self.root / fix["baseline_review"]),
                               "--out", str(draft_path)]), 0)
        draft = json.loads(draft_path.read_text())
        self.assertEqual(len(draft["fix"]["checks"]), 2)
        self.assertTrue(all(row["result"] == "未复验" for row in draft["fix"]["checks"]))
        self.assertTrue(Path(draft["fix"]["baseline_report"]).is_file())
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
        fix = self.prepare_fix()
        report_path = self.root / fix["baseline_report"]
        workbook = load_workbook(report_path)
        workbook.active.append(["IOS", None, "P-OLD 历史问题", "P1", "已修复", None])
        workbook.save(report_path)
        workbook.close()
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
        Image.new("RGB", (30, 30), "white").save(self.root / "after-2.png")
        after = {"image": str(self.root / "after-2.png"), "bbox": [0, 0, 12, 9]}
        for row in draft["fix"]["checks"]:
            row.update(result="通过", note="本轮实际运行已与设计一致", after=after)
        draft["fix"]["regressions"][0].update(
            result="无新增或加重", note="已对照设计、修前与本轮截图",
            design={"image": str(self.root / "design.png"), "bbox": [0, 0, 12, 9]},
            before={"image": str(self.root / "after.png"), "bbox": [0, 0, 12, 9]}, after=after)
        next_path.write_text(json.dumps(draft))
        self.assertEqual(main(["check-fix", "--review", str(next_path)]), 0)
        report = load_workbook(report_path)
        self.assertEqual([report.active[f"E{row}"].value for row in (2, 3)], ["已修复", "已修复"])
        report.close()
        completed_bytes = report_path.read_bytes()
        self.assertEqual(main(["check-fix", "--review", str(self.path)]), 2)
        self.assertEqual(report_path.read_bytes(), completed_bytes)

    def test_original_id_missing_from_baseline_mapping_blocks_fix(self):
        self.prepare_fix()
        baseline = self.root / "baseline.json"
        data = json.loads(baseline.read_text())
        data["issues"] = []
        baseline.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "问题 ID 不一致"):
            validate_fix(self.review, self.root)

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
