import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

from openpyxl import load_workbook
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import device_review
import ui_review


class DeviceReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.design = self.base / "design.png"
        self.screen = self.base / "device.png"
        self.out = self.base / "result"
        self.record = self.out / "review.json"
        Image.new("RGB", (100, 100), "white").save(self.design)
        self.make_screen(100)

    def make_screen(self, width):
        img = Image.new("RGB", (width, 99), "white")
        ImageDraw.Draw(img).rectangle((20, 30, 34, 44), fill="black")
        img.save(self.screen)

    def compare(self, *arguments, local=True):
        args = ["--device", str(self.screen), "--out", str(self.out),
                "--device-name", "IOS", "--page", "签到 / 默认态", "--mode", "rem"]
        if local:
            args += ["--design", str(self.design)]
        return device_review.main(args + list(arguments))

    def read(self):
        return json.loads(self.record.read_text(encoding="utf-8"))

    def save(self, value):
        self.record.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

    def test_one_pixel_short_still_detects_known_difference(self):
        expected = self.screen.read_bytes()
        self.assertEqual(self.compare(), 0)
        review = self.read()
        self.assertEqual(review["pixel_comparison_region"]["design_unpaired"], [[0, 99, 100, 1]])
        self.assertEqual(review["pixel_comparison_region"]["device_unpaired"], [])
        self.assertEqual(len(review["findings"]), 1)
        for side in ("design", "actual"):
            self.assertEqual(review["findings"][0][side + "_evidence"]["bbox"], [20, 30, 15, 15])
        self.assertEqual((self.out / review["device_image"]["original"]).read_bytes(), expected)
        self.assertEqual(self.screen.read_bytes(), expected)
        self.assertEqual(review["review_status"], "待逐项验收")
        self.assertEqual(review["issues"], [])
        self.assertFalse(list(self.out.glob("*.xlsx")))
        with Image.open(self.out / "difference-candidates.png") as heat:
            self.assertEqual(heat.size, (100, 99))

    def test_translation_does_not_count_unmatched_strip_as_defect(self):
        design = Image.new("RGB", (100, 100), "white")
        ImageDraw.Draw(design).rectangle((20, 40, 34, 54), fill="black")
        design.save(self.design)
        self.assertEqual(self.compare("--offset-y", "10"), 0)
        review = self.read()
        self.assertEqual(review["findings"], [])
        self.assertEqual(review["pixel_comparison_region"]["design_unpaired"], [[0, 0, 100, 10]])
        self.assertEqual(review["pixel_comparison_region"]["device_unpaired"], [[0, 90, 100, 9]])
        self.assertEqual(len(review["reverse_review"]), 3)

    def test_px_narrow_screen_keeps_its_scale_and_right_alignment(self):
        self.make_screen(80)
        self.assertEqual(self.compare("--mode", "px", "--target-width", "80", "--already-2x",
                                      "--alignment", "right"), 0)
        review = self.read()
        self.assertEqual(review["device_image"]["size"], [80, 99])
        self.assertEqual(review["findings"][0]["actual_evidence"]["bbox"], [20, 30, 15, 15])
        self.assertEqual(review["findings"][0]["design_evidence"]["bbox"], [40, 30, 15, 15])

    def test_design_y_translates_evidence_to_long_original(self):
        Image.new("RGB", (100, 150), "white").save(self.design)
        self.assertEqual(self.compare("--design-y", "70"), 0)
        draft = self.read()
        self.assertEqual(draft["findings"][0]["design_evidence"]["bbox"], [20, 100, 15, 15])
        self.assertEqual(draft["pixel_comparison_region"]["device_unpaired"], [[0, 80, 100, 19]])

    def test_invalid_settings_do_not_create_a_batch(self):
        for args in (("--offset-y", "100"), ("--design-y", "100"), ("--pixel-threshold", "0"),
                     ("--mode", "px", "--target-width", "100", "--screenshot-scale", "nan"),
                     ("--mode", "px", "--target-width", "100", "--already-2x", "--screenshot-scale", "2")):
            with self.subTest(args=args):
                self.assertEqual(self.compare(*args), 2)
                self.assertFalse(self.out.exists())

    def test_snapshot_keeps_visible_layer_coverage_when_asset_format_is_missing(self):
        bounds = {"x": 0, "y": 0, "width": 50, "height": 50}
        tree = self.base / "figma-page.json"
        page = {"type": "CANVAS", "id": "0:1", "children": [
            {"type": "FRAME", "id": "1:1", "absoluteBoundingBox": bounds, "exportSettings": [{}],
             "children": [{"type": "RECTANGLE", "id": "1:2", "absoluteBoundingBox": bounds}]},
        ]}
        tree.write_text(json.dumps(page), encoding="utf-8")
        digest = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
        manifest = {
            "source": "figma-rest", "snapshot": tree.name, "snapshot_sha256": digest(tree),
            "version": "10", "file_key": "abc", "page_id": "0:1",
            "scopes": [{"frame_id": "1:1", "reference": {"path": self.design.name, "scale": 2,
                       "size": [100, 100], "status": "downloaded", "sha256": digest(self.design)}}],
        }
        (self.base / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        self.assertEqual(self.compare("--figma-snapshot", str(self.base), "--frame-id", "1-1", local=False), 0)
        review = self.read()
        self.assertEqual(review["design_source"]["version"], "10")
        self.assertEqual([row["node_id"] for row in review["coverage"]], ["1:1", "1:2"])
        self.assertEqual(review["coverage"][1]["design"]["bbox"], [0, 0, 100, 100])
        self.assertEqual(review["asset_review"]["scopes"][0]["source_status"], "unavailable")
        self.assertEqual(len(review["findings"]), 1)

    def test_tampered_candidates_and_missing_reverse_block_official_export(self):
        self.assertEqual(self.compare(), 0)
        review = self.read()
        candidate = review["findings"][0]
        review["review_status"] = "部分验收"
        review["issues"] = [{"id": "IOS-01", "description": "卡片出现多余色块", "device": "IOS",
                             "priority": "P1",
                             "evidence": next(self.out.glob("evidence/crops/*.jpg")).relative_to(self.out).as_posix()}]
        review["coverage"] = [{
            "scope": review["asset_review"]["scopes"][0]["scope"], "node_id": "actual:block",
            "result": "差异", "note": "原图对应位置多出一个黑色色块。",
            "design": candidate["design_evidence"], "actual": candidate["actual_evidence"], "issue_id": "IOS-01",
        }]
        review["candidate_review"] = [{"candidate_id": candidate["id"], "result": "登记问题",
                                       "issue_id": "IOS-01", "note": "已查原图中的黑块和设计白底。"}]
        reverse = review.pop("reverse_review")
        self.save(review)
        with self.assertRaisesRegex(ValueError, "反向复核"):
            ui_review.export_final_report(self.record)
        for row in reverse:
            row.update(result="已复核", note="核对截图与设计的对应范围。")
        review["reverse_review"] = reverse
        review["findings"] = []
        self.save(review)
        with self.assertRaisesRegex(ValueError, "候选或扫描范围"):
            ui_review.export_final_report(self.record)
        review["findings"] = [candidate]
        self.save(review)
        original = self.out / review["device_image"]["original"]
        raw = original.read_bytes()
        original.write_bytes(raw + b"edited")
        with self.assertRaisesRegex(ValueError, "截图、设计原图或 Figma 快照已变化"):
            ui_review.export_final_report(self.record)
        original.write_bytes(raw)
        report = ui_review.export_final_report(self.record)
        with report.open("rb") as stream:
            workbook = load_workbook(stream)
            self.assertEqual(workbook.sheetnames, ["验收问题"])
            self.assertEqual(workbook.active["C2"].value, "IOS-01 卡片出现多余色块")
            workbook.close()
        self.assertEqual([path.resolve() for path in self.out.glob("*.xlsx")], [report.resolve()])
        with self.assertRaisesRegex(ValueError, "登记已存在"):
            ui_review.export_final_report(self.record)
