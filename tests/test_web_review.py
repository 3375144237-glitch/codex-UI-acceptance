import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import figma_source
import ui_review
import web_measure
import web_review
from test_figma_source import FakeFigmaREST


class WebReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.snapshot = self.root / "snapshot"
        figma_source.fetch_design(FakeFigmaREST(), "abc", "0:1", ["1:1"], self.snapshot)
        self.measurements = self.root / "measurements.json"
        self.measurements.write_text(json.dumps([
            {"id": "图标宽度", "measure": "width", "node_id": "1:2", "selector": ".icon"},
        ]), encoding="utf-8")
        self.before_path, self.before = self.capture("before", "red", 1)

    def capture(self, folder, color, day, page="测试默认页"):
        out = self.root / folder

        def fake_capture(args, viewport, specs, png):
            image = Image.new("RGB", (200, 160), (30, 40, 50))
            ImageDraw.Draw(image).rectangle((8, 8, 47, 47), fill=color)
            image.save(png)
            return {
                "css_size": [100, 80], "viewport": [100, 50], "screenshot_size": [200, 160],
                "device_pixel_ratio": 2, "visual_viewport_scale": 1, "browser": "测试浏览器",
                "url": args.url, "time": f"2026-12-0{day}T08:00:00Z",
                "nodes": {".icon": {"box": [4, 4, 19 if color in ("red", "blue") else 20, 20]}}, "tagged": [
                    {"node_id": "1-1", "selector": "main", "box": [0, 0, 100, 80]},
                    {"node_id": "1:2", "selector": ".icon", "box": [4, 4, 20, 20]},
                    {"node_id": "1:3", "selector": ".a", "box": [32, 4, 40, 20]},
                    {"node_id": "1:3", "selector": ".b", "box": [32, 24, 40, 20]},
                    {"node_id": "9:9", "selector": ".extra", "box": [60, 50, 10, 10]},
                ],
            }
        argv = ["compare-web", "--figma-snapshot", str(self.snapshot), "--url", "http://localhost:9000",
                "--viewport", "100x50", "--mode", "rem", "--out", str(out), "--page", page,
                "--measurements", str(self.measurements)]
        with patch.object(web_measure, "capture_web", side_effect=fake_capture):
            review = ui_review.prepare_web_session(ui_review.build_parser().parse_args(argv))
        return out / "review.json", review

    def ready(self):
        review = copy.deepcopy(self.before)
        review["review_status"] = "已验收"
        review["coverage"][0].update(result="通过", note="已按截图核对画板整体布局。")
        review["coverage"][1].update(result="差异", note="已核对图标填充颜色。", issue_id="WEB-1")
        review["coverage"][2].update(result="不适用", note="合成场景按设计说明排除了此文本。")
        for row in review["reverse_review"]:
            row.update(result="已复核", note="已对照此段，差异归入对应图层。")
        review["issues"] = [{"id": "WEB-1", "device": "PC", "description": "图标颜色有差异", "priority": "P1",
                             "evidence": "忽略自填图片.png",
                             "repair_criteria": [{"id": "fill", "kind": "visual", "expectation": "图标填充色与设计一致"}]}]
        review["candidate_review"] = [{"candidate_id": finding["id"], "result": "登记问题", "issue_id": "WEB-1",
                                       "note": "已和原图核对。"} for finding in review["findings"]]
        # A byte-identical original asset does not imply its rendered colors or dimensions match.
        source = review["design_baseline"]["reference"]
        asset = review["asset_review"]["scopes"][0]["checks"][0]
        copied = "inputs/same-asset.png"
        (self.before_path.parent / copied).write_bytes((self.before_path.parent / source).read_bytes())
        asset.update(result="whole", design_asset=source, used_asset=copied, usage="合成等字节素材")
        return review

    def write(self, path, review):
        path.write_text(json.dumps(review, ensure_ascii=False), encoding="utf-8")

    def test_inventory_has_no_automatic_passes_and_covers_entire_actual(self):
        rows = self.before["coverage"]
        self.assertEqual([r["node_id"] for r in rows], ["1:1", "1:2", "1:3"])
        self.assertTrue(all(r["result"] == "未验收" for r in rows))
        self.assertEqual([r["matching"] for r in rows], ["tagged", "tagged", "ambiguous"])
        self.assertEqual(rows[1]["actual"]["bbox"], [8, 8, 40, 40])
        self.assertEqual(self.before["unmatched_web_tags"][0]["node_id"], "9:9")
        self.assertEqual([r["evidence"]["bbox"] for r in self.before["reverse_review"]],
                         [[0, 0, 200, 100], [0, 100, 200, 60]])

    def test_export_rejects_missing_rows_changed_candidates_and_unrelated_original(self):
        ready = self.ready()
        for label, modify, expected in [
            ("missing forward", lambda r: r["coverage"].pop(), "未逐项覆盖"),
            ("missing reverse", lambda r: r["reverse_review"].pop(), "反向覆盖清单缺项"),
            ("unreviewed reverse", lambda r: r["reverse_review"][0].update(result="未验收"), "尚未反向复核"),
            ("changed reverse bbox", lambda r: r["reverse_review"][0]["evidence"].update(bbox=[0, 0, 2, 2]), "范围已变化"),
            ("changed candidates", lambda r: (r.update(findings=[], candidate_review=[])), "候选已被删改"),
            ("unrelated originals", lambda r: r["coverage"][1]["actual"].update(image="inputs/same-asset.png"), "网页原始截图"),
            ("initial note", lambda r: r["coverage"][1].update(note=self.before["coverage"][1]["note"]), "待核说明"),
        ]:
            with self.subTest(label=label):
                review = copy.deepcopy(ready)
                modify(review)
                self.write(self.before_path, review)
                with self.assertRaisesRegex(ValueError, expected):
                    ui_review.export_final_report(self.before_path)
        self.assertFalse((self.before_path.parent / ui_review.FINAL_FILENAME).exists())

    def test_export_embeds_one_locally_derived_image_in_existing_format(self):
        self.write(self.before_path, self.ready())
        report = ui_review.export_final_report(self.before_path)
        workbook = load_workbook(report)
        try:
            self.assertEqual(workbook.sheetnames, ["验收问题"])
            self.assertEqual([cell.value for cell in workbook.active[1]], ui_review.FINAL_HEADERS)
            self.assertEqual(workbook.active["E2"].value, "待修复")
            self.assertEqual(len(workbook.active._images), 1)
        finally:
            workbook.close()

    def test_partial_export_keeps_uncertain_candidates_out_of_excel(self):
        review = self.ready()
        decision = review["candidate_review"][0]
        decision.update(result="未验收", note="证据不足，需补无干扰截图。")
        decision.pop("issue_id")
        self.write(self.before_path, review)
        with self.assertRaisesRegex(ValueError, "须登记问题"):
            ui_review.export_final_report(self.before_path)
        review["review_status"] = "部分验收"
        review["reverse_review"][0].update(result="未验收", note="首屏顶部遮挡，待补采。")
        self.write(self.before_path, review)
        report = ui_review.export_final_report(self.before_path)
        workbook = load_workbook(report)
        try:
            self.assertEqual(workbook.active.max_row, 2)
            self.assertTrue(workbook.active["C2"].value.startswith("WEB-1 "))
        finally:
            workbook.close()

    def test_fix_requires_same_scope_and_new_region_evidence_and_updates_original(self):
        self.write(self.before_path, self.ready())
        report = ui_review.export_final_report(self.before_path)
        original = report.read_bytes()
        ticket = self.root / "fix.json"
        ui_review.prepare_fix_review(report, self.before_path, ticket)
        fix = json.loads(ticket.read_text(encoding="utf-8"))["fix"]

        def repair(folder, color, page, conclusion):
            path, review = self.capture(folder, color, 2, page)
            review["fix"] = copy.deepcopy(fix)
            review["review_status"] = "部分验收"
            row = review["coverage"][1]
            check, = review["fix"]["checks"]
            check.update(result=conclusion, note="复验图标区域。", design=row["design"], after=row["actual"])
            regression, = review["fix"]["regressions"]
            regression.update(result="无新增或加重", note="复验相邻区域。", design=row["design"],
                              before=check["after"] | {"image": str(self.before_path.parent / row["actual"]["image"])},
                              after=row["actual"])
            review["candidate_review"] = [{"candidate_id": item["id"], "result": "确认无差异",
                                           "note": "合成测试复核。"} for item in review["findings"]]
            self.write(path, review)
            return path

        with self.assertRaisesRegex(ValueError, "像素相同"):
            ui_review.sync_fix_report(repair("same", "red", "测试默认页", "通过"))
        with self.assertRaisesRegex(ValueError, "页面状态"):
            ui_review.sync_fix_report(repair("other", "blue", "其他状态", "通过"))
        with self.assertRaisesRegex(ValueError, "仍有差异或未完成同项复测"):
            ui_review.sync_fix_report(repair("still", "blue", "测试默认页", "通过"))
        self.assertEqual(report.read_bytes(), original)
        pending_path = self.root / "pending.json"
        draft = json.loads(ticket.read_text(encoding="utf-8"))
        self.write(pending_path, draft)
        _, completed, pending, _ = ui_review.sync_fix_report(pending_path)
        self.assertEqual((completed, pending), (0, 1))
        new_ticket = self.root / "new-fix.json"
        ui_review.prepare_fix_review(report, pending_path, new_ticket)
        fix = json.loads(new_ticket.read_text(encoding="utf-8"))["fix"]
        _, completed, pending, _ = ui_review.sync_fix_report(repair("new", (30, 40, 50), "测试默认页", "通过"))
        self.assertEqual((completed, pending), (1, 0))
        workbook = load_workbook(report)
        try:
            self.assertEqual(workbook.active["E2"].value, "已修复")
        finally:
            workbook.close()

    def test_locked_numeric_criterion_must_match_captured_measurement(self):
        before = self.ready()
        before["issues"][0]["repair_criteria"].append({
            "id": "width", "kind": "numeric", "expectation": "图标宽 40 归一后像素",
            "expected": 40, "unit": "归一后 px", "tolerance": 0.5, "measurement_id": "图标宽度",
        })
        self.write(self.before_path, before)
        report = ui_review.export_final_report(self.before_path)
        ticket = self.root / "numeric.json"
        self.assertEqual(ui_review.prepare_fix_review(report, self.before_path, ticket), 2)
        path, review = self.capture("numeric", (30, 40, 50), 2)
        review.update(fix=json.loads(ticket.read_text())["fix"], review_status="部分验收")
        row = review["coverage"][1]
        for check in review["fix"]["checks"]:
            check.update(result="通过", note="已对照新截图核验该项。", design=row["design"], after=row["actual"])
        numeric = next(check for check in review["fix"]["checks"] if check["criterion_id"] == "width")
        numeric["observed"] = 40.25
        review["fix"]["regressions"][0].update(
            result="无新增或加重", note="已核对相邻区域。", design=row["design"],
            before=before["coverage"][1]["actual"] | {"image": str(self.before_path.parent / row["actual"]["image"])},
            after=row["actual"],
        )
        review["candidate_review"] = [{"candidate_id": item["id"], "result": "确认无差异", "note": "合成复核。"}
                                       for item in review["findings"]]
        self.write(path, review)
        with self.assertRaisesRegex(ValueError, "同项实测记录不一致"):
            ui_review.sync_fix_report(path)
        numeric["observed"] = 40
        self.write(path, review)
        self.assertEqual(ui_review.sync_fix_report(path)[1:3], (1, 0))


if __name__ == "__main__":
    unittest.main()
