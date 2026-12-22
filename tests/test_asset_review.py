import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image
from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from asset_review import find_asset_markers, validate_asset_review
from ui_review import export_final_report, main


def box(x=0, y=0, w=10, h=10):
    return {"x": x, "y": y, "width": w, "height": h}


def scene():
    return {"id": "page", "type": "CANVAS", "children": [
        {"id": "frame", "type": "FRAME", "absoluteBoundingBox": box(w=100, h=100), "children": [
            {"id": "header", "type": "GROUP", "exportSettings": [{"format": "PNG"}],
             "absoluteBoundingBox": box(), "children": [
                 {"id": "text", "type": "TEXT", "absoluteBoundingBox": box()},
                 {"id": "badge", "type": "GROUP", "exportSettings": [{"format": "PNG"}],
                  "absoluteBoundingBox": box()},
             ]},
            {"id": "apparent", "type": "TEXT", "name": "切图标签"},
            {"id": "hidden", "type": "GROUP", "visible": False, "children": [
                {"id": "hidden-export", "type": "RECTANGLE", "exportSettings": [{"format": "PNG"}]},
            ]},
        ]},
        {"id": "slice", "type": "SLICE", "absoluteBoundingBox": box(w=30, h=30)},
        {"id": "outside", "type": "SLICE", "absoluteBoundingBox": box(x=100)},
        {"id": "adjacent", "type": "FRAME", "exportSettings": [{"format": "PNG"}],
         "absoluteBoundingBox": box(x=0)},
    ]}


class AssetReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "page.json").write_text(json.dumps(scene()), encoding="utf-8")
        Image.new("RGBA", (30, 30), (80, 100, 120, 120)).save(self.root / "original.png")
        shutil.copyfile(self.root / "original.png", self.root / "used.png")
        self.scope = {
            "scope": "示例页 / 默认态", "source_status": "scanned", "snapshot": "page.json",
            "frame_id": "frame",
            "checks": [
                self.whole("header"),
                {"node_id": "badge", "result": "covered_by", "parent_id": "header", "usage": "整张图"},
                self.whole("slice"),
            ],
        }
        self.review = {"review_status": "已验收", "issues": [], "asset_review": {"scopes": [self.scope]}}
        self.path = self.root / "review.json"

    def whole(self, node_id):
        return {
            "node_id": node_id, "result": "whole", "usage": "检查了实际图片引用和完整区域",
            "design_asset": "original.png", "used_asset": "used.png",
        }

    def save(self):
        self.path.write_text(json.dumps(self.review), encoding="utf-8")

    def test_full_tree_finds_export_and_intersecting_slice_without_name_heuristic(self):
        marked = find_asset_markers(scene(), "frame")
        self.assertEqual(set(marked), {"header", "badge", "slice"})
        self.assertEqual(marked["slice"][0], ["PNG"])
        self.assertEqual(validate_asset_review(self.review, self.root, implementation=True), (1, 3))
        self.save()
        self.assertEqual(main(["check-assets", "--review", str(self.path)]), 0)

    def test_export_uses_settings_on_instances_and_slice_is_counted_once(self):
        page = scene()
        children = page["children"][0]["children"]
        children.extend([
            {
                "id": "instance", "type": "INSTANCE", "name": "图层 42",
                "exportSettings": [{"format": "PNG", "constraint": {"type": "SCALE", "value": 1}}],
            },
            {"id": "only-name", "type": "GROUP", "name": "切图", "exportSettings": []},
        ])
        page["children"][1]["exportSettings"] = [{"format": "SVG"}]
        marked = find_asset_markers(page, "frame")
        self.assertEqual(set(marked), {"header", "badge", "slice", "instance"})
        self.assertEqual(marked["instance"][0], ["PNG"])
        self.assertEqual(marked["slice"][0], ["SVG"])

    def test_omission_or_blank_marks_cannot_export(self):
        self.scope["checks"].pop()
        self.save()
        with self.assertRaisesRegex(ValueError, "遗漏 slice"):
            export_final_report(self.path)
        self.scope["checks"] = []
        self.save()
        with self.assertRaisesRegex(ValueError, "遗漏 badge, header, slice"):
            export_final_report(self.path)
        self.assertFalse((self.root / "验收问题.xlsx").exists())
        self.assertEqual(main(["check-assets", "--review", str(self.path)]), 2)

    def test_no_snapshot_cannot_be_treated_as_no_marks(self):
        self.scope["checks"] = []
        with self.assertRaises(FileNotFoundError):
            self.scope["snapshot"] = "absent.json"
            validate_asset_review(self.review, self.root)
        self.scope = {"scope": "截图页", "source_status": "unavailable", "reason": "仅有截图", "checks": []}
        self.review["asset_review"]["scopes"] = [self.scope]
        with self.assertRaisesRegex(ValueError, "部分验收"):
            validate_asset_review(self.review, self.root)
        self.review["review_status"] = "部分验收"
        self.assertEqual(validate_asset_review(self.review, self.root), (1, 0))
        with self.assertRaisesRegex(ValueError, "不能交付实现"):
            validate_asset_review(self.review, self.root, implementation=True)

    def test_can_report_confirmed_split_with_issue_but_it_blocks_implementation(self):
        self.scope["checks"][-1] = {
            "node_id": "slice", "result": "issue", "reason": "将标记内文字拆出", "issue_id": "A-01",
        }
        with self.assertRaisesRegex(ValueError, "正式问题 ID"):
            validate_asset_review(self.review, self.root)
        self.review["issues"].append({
            "id": "A-01", "device": "IOS", "description": "将标记内文字拆出",
            "priority": "P1", "evidence": "original.png",
        })
        self.review["coverage"] = [{
            "scope": self.scope["scope"], "node_id": node,
            "result": "差异" if node == "slice" else "通过",
            "issue_id": "A-01" if node == "slice" else None,
            "note": "核对设计与实际截图的同一范围",
            "design": {"image": "original.png", "bbox": [0, 0, 30, 30]},
            "actual": {"image": "used.png", "bbox": [0, 0, 30, 30]},
        } for node in ("slice", "frame", "header", "badge", "text", "apparent")]
        self.save()
        self.assertEqual(load_workbook(export_final_report(self.path)).active["C2"].value,
                         "A-01 将标记内文字拆出")
        with self.assertRaisesRegex(ValueError, "仍有已确认的切图问题"):
            validate_asset_review(self.review, self.root, implementation=True)

    def test_pending_marker_needs_partial_status(self):
        self.scope["checks"][-1] = {"node_id": "slice", "result": "unverified", "reason": "无资源访问权"}
        with self.assertRaisesRegex(ValueError, "部分验收"):
            validate_asset_review(self.review, self.root)
        self.review["review_status"] = "部分验收"
        self.assertEqual(validate_asset_review(self.review, self.root), (1, 3))
        with self.assertRaisesRegex(ValueError, "不能交付实现"):
            validate_asset_review(self.review, self.root, implementation=True)

    def test_png_with_different_content_and_fake_png_are_rejected(self):
        Image.new("RGBA", (30, 30), "red").save(self.root / "used.png")
        with self.assertRaisesRegex(ValueError, "与 Figma 原导出文件不同"):
            validate_asset_review(self.review, self.root)
        for name in ("original.png", "used.png"):
            (self.root / name).write_text('<svg viewBox="0 0 30 30"/>', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "有效的 PNG"):
            validate_asset_review(self.review, self.root)

    def test_only_complete_ancestor_or_enclosing_slice_may_cover_marker(self):
        self.scope["checks"][1]["parent_id"] = "slice"
        self.assertEqual(validate_asset_review(self.review, self.root), (1, 3))
        self.scope["checks"][1], self.scope["checks"][2] = (
            self.whole("badge"),
            {"node_id": "slice", "result": "covered_by", "parent_id": "badge", "usage": "错误关联"},
        )
        with self.assertRaisesRegex(ValueError, "完整覆盖"):
            validate_asset_review(self.review, self.root)

    def test_rescans_each_page_state_even_when_design_snapshot_reused(self):
        self.review["asset_review"]["scopes"].append({
            **self.scope, "scope": "示例页 / 展开态", "checks": [self.whole("slice")],
        })
        with self.assertRaisesRegex(ValueError, "展开态.*遗漏 badge, header"):
            validate_asset_review(self.review, self.root)


if __name__ == "__main__":
    unittest.main()
