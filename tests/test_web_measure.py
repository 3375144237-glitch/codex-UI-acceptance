import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw
from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ui_review
import web_design
import web_figma
import web_measure
from review_checks import validate_candidate_review
from test_figma_source import FakeFigmaREST, page_tree


def spec(name, measurement, selector, **kwargs):
    return {"id": name, "measure": measurement, "selector": selector, "tolerance": 0.5, **kwargs}


class WebMeasureTests(unittest.TestCase):
    def run_checks(self, specs, nodes, images=None):
        return web_measure.measure_candidates(
            specs, {"css_size": [375, 1540], "nodes": nodes, "images": images or []},
            (1125, 4620), 3, (750, 3080), "design-prepared.png", "测试",
        )

    def test_sizes_and_signed_gaps_follow_prepared_scale(self):
        specs = [
            spec("面板", "height", ".panel", expected=189),
            spec("宽", "width", ".panel", expected=200),
            spec("首周", "gap-y", ".weekdays", to=".row", expected=32),
            spec("重叠", "gap-x", ".panel", to=".icon", expected=-8),
        ]
        nodes = {
            ".panel": {"box": [16, 300, 100, 90]},
            ".weekdays": {"box": [30, 200, 150, 16]},
            ".row": {"box": [30, 228, 150, 26]},
            ".icon": {"box": [112, 304, 10, 10]},
        }
        checks, findings = self.run_checks(specs, nodes)
        self.assertEqual([(c["status"], c["delta"]) for c in checks],
                         [("待确认", -9), ("容差内", 0), ("待确认", -8), ("容差内", 0)])
        self.assertEqual(len(findings), 2)
        self.assertEqual(findings[0]["actual_evidence"]["bbox"], [48, 900, 300, 270])
        self.assertEqual(findings[0]["bbox"], {"x": 32, "y": 600, "width": 200, "height": 180})

    def test_image_uses_content_not_border_box_and_avoids_duplicate_auto_check(self):
        image = {"intrinsic": [582, 96], "content": [287, 48], "object_fit": "fill", "mime_type": "image/png"}
        node = {"box": [42, 614, 291, 52], "image": image, "image_index": 1}
        checks, findings = self.run_checks(
            [spec("按钮饰边", "image-ratio", ".sheen", design_bbox=[84, 1228, 582, 96])],
            {".sheen": node}, [{**node, "selector": "#auto"}],
        )
        self.assertEqual(len(checks), 1)
        self.assertEqual((checks[0]["expected"], checks[0]["actual"], checks[0]["delta"]), (582, 574, -8))
        self.assertEqual(findings[0]["design_evidence"]["bbox"], [84, 1228, 582, 96])
        self.assertEqual(findings[0]["status"], "待确认")

    def test_automatic_raster_stretch_and_unmeasured_cases(self):
        image = {"intrinsic": [100, 50], "content": [40, 30], "object_fit": "fill", "mime_type": "image/png"}
        image_nodes = [
            {"selector": "#raster", "box": [4, 4, 40, 30], "image": image},
            {"selector": "#crop", "box": [4, 4, 40, 30], "image": {**image, "object_fit": "cover"}},
            {"selector": "#svg", "box": [4, 4, 40, 30], "image": {**image, "mime_type": "image/svg+xml"}},
            {"selector": "#loading", "box": [4, 4, 40, 30]},
            {"selector": "#outside", "box": [374, 4, 40, 30], "image": image},
        ]
        checks, findings = self.run_checks(
            [spec("重复", "width", ".duplicate", expected=50),
             spec("缺少", "width", ".missing", expected=50),
             spec("变形", "image-ratio", ".transformed"),
             spec("元素别名", "gap-x", ".first", to=".alias", expected=8)],
            {".duplicate": {"reason": "匹配 2 个元素"},
             ".missing": {"reason": "匹配 0 个元素"},
             ".transformed": {"reason": "元素或祖先存在旋转"},
             ".first": {"box": [4, 4, 40, 30], "element_key": "#a"},
             ".alias": {"box": [4, 4, 40, 30], "element_key": "#a"}},
            image_nodes,
        )
        self.assertEqual([f["id"] for f in findings], ["网页图片-1"])
        self.assertEqual(sum(r["status"] == "未测" for r in checks), 8)
        self.assertTrue(all(c.get("reason") for c in checks if c["status"] == "未测"))

    def test_unpaired_borders_are_disjoint_and_screenshot_scale_is_verified(self):
        self.assertEqual(web_measure.paired_regions((90, 160), (120, 110)), {
            "alignment": "top-left", "compared_bbox": [0, 0, 90, 110],
            "design_unpaired": [[0, 110, 90, 50]], "actual_unpaired": [[90, 0, 30, 110]],
        })
        capture = {"css_size": [375, 1540], "screenshot_size": [750, 3080], "device_pixel_ratio": 2}
        self.assertEqual(web_measure.screenshot_scale(capture, (750, 3080)), 2)
        with self.assertRaisesRegex(ValueError, "无法可靠换算"):
            web_measure.screenshot_scale(capture, (750, 3150))

    def test_rejects_missing_design_basis_and_invalid_original_bbox(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "measurements.json"
            row = spec("高度", "height", ".box", expected=100)
            path.write_text(json.dumps([row]), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "设计依据"):
                web_measure.load_measurements(path, (200, 300))
            row.update(design_basis="已读节点 1:2", design_bbox=[0, 250, 100, 100])
            path.write_text(json.dumps([row]), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "design_bbox"):
                web_measure.load_measurements(path, (200, 300))


class CompareWebTests(unittest.TestCase):
    def test_figma_live_then_offline_pins_measurements_and_checks_export_baseline(self):
        fake = FakeFigmaREST()
        get = fake.get
        def rest(path, **params):
            if path == "files/abc":
                fake.calls.append((path, params))
                return {"version": "42", "document": {"children": [page_tree()]}}
            return get(path, **params)
        fake.get = rest
        captures = []

        def fake_capture(args, viewport, specs, png):
            captures.append(specs)
            Image.new("RGB", (200, 160), "white").save(png)
            return {
                "css_size": [100, 80], "screenshot_size": [200, 160], "device_pixel_ratio": 2,
                "nodes": {'[data-node-id="1:2"]': {"box": [4, 4, 20, 20]},
                          '[data-node-id="1:3"]': {"box": [28, 4, 40, 20]}},
            }

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = root / "checks.json"
            settings.write_text(json.dumps([
                {"id": "gap", "measure": "gap-x", "node_id": "1-2", "to_node_id": "1:3"},
                {"id": "missing", "measure": "width", "node_id": "9:9"},
            ]), encoding="utf-8")
            base = [
                "compare-web", "--url", "http://localhost:9000", "--viewport", "100x80",
                "--mode", "rem", "--measurements", str(settings),
            ]
            out = root / "live"
            again = root / "again"
            backup = root / "backup.png"
            Image.new("RGB", (12, 12), "red").save(backup)
            with patch.object(web_measure, "capture_web", side_effect=fake_capture), patch.object(
                web_figma.figma, "FigmaREST", side_effect=[fake, AssertionError("cache requested REST")],
            ) as client:
                self.assertEqual(ui_review.main(base + [
                    "--figma", "https://www.figma.com/design/abc/mock?node-id=1-1", "--design", str(backup),
                    "--out", str(out),
                ]), 0)
                self.assertEqual(ui_review.main(base + [
                    "--figma", "https://www.figma.com/design/abc/mock?node-id=1-1",
                    "--figma-snapshot", str(out / "inputs/figma"), "--out", str(again),
                ]), 0)
                self.assertEqual(ui_review.main(base + [
                    "--figma-snapshot", str(out / "inputs/figma"), "--figma-version", "43",
                    "--out", str(root / "mismatch"),
                ]), 2)
                client.assert_called_once()
            self.assertEqual(len(captures), 2)
            self.assertEqual([p for p, _ in fake.calls], ["files/abc", "files/abc/nodes", "images/abc"])
            self.assertTrue(all(args["version"] == "42" for _, args in fake.calls[1:]))
            first, second = [ui_review.load_review(folder) for folder in (out, again)]
            self.assertEqual(first["design_baseline"]["acquisition"], "rest")
            self.assertEqual(second["design_baseline"]["acquisition"], "cache")
            self.assertEqual(first["design"]["size"], [200, 160])
            for folder, method in ((out, "rest"), (again, "cache")):
                trace = json.loads((folder / web_design.TRACE).read_text())
                self.assertEqual(trace["used"]["source"], method)
                self.assertEqual(trace["attempts"], [{"source": method, "status": "ready"}])
            self.assertEqual(first["web_measurements"], second["web_measurements"])
            gap, missing = first["web_measurements"]
            self.assertEqual((gap["expected"], gap["actual"], gap["delta"]), (16, 8, -8))
            self.assertEqual(missing["status"], "未测")
            self.assertTrue(second["asset_review"]["scopes"][0]["checks"])
            web_figma.validate_export(second, again)
            # Removing the provenance record is caught while the run's inputs remain.
            changed = {key: value for key, value in second.items() if key != "design_baseline"}
            with self.assertRaisesRegex(ValueError, "design_baseline"):
                web_figma.validate_export(changed, again)
            path = again / second["design_baseline"]["reference"]
            path.write_bytes(b"synthetic damage")
            with self.assertRaisesRegex(ValueError, "参考图"):
                web_figma.validate_export(second, again)

            interrupted = root / "interrupted"
            with patch.object(web_measure, "capture_web", side_effect=ValueError("模拟网页超时")):
                self.assertEqual(ui_review.main(base + [
                    "--figma-snapshot", str(out / "inputs/figma"), "--out", str(interrupted),
                ]), 2)
            self.assertTrue((interrupted / "inputs/figma/manifest.json").is_file())
            self.assertFalse((interrupted / "review.json").exists())

    def test_different_heights_keep_candidates_and_never_emit_workbook(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / "out"
            design = root / "design.png"
            Image.new("RGB", (100, 120), "white").save(design)
            config = root / "measurements.json"
            config.write_text(json.dumps(
                [spec("宽", "width", "#box", expected=22, design_basis="合成设计节点")],
            ), encoding="utf-8")

            def fake_capture(args, viewport, specs, png):
                image = Image.new("RGB", (200, 160), "white")
                ImageDraw.Draw(image).rectangle((30, 20, 70, 56), fill="black")
                image.save(png)
                return {"css_size": [100, 80], "screenshot_size": [200, 160], "device_pixel_ratio": 2,
                        "nodes": {"#box": {"box": [15, 10, 20, 18]}}}

            command = [
                "compare-web", "--url", "http://localhost:9000", "--design", str(design),
                "--measurements", str(config), "--viewport", "100x80", "--mode", "rem", "--out", str(out),
            ]
            with patch.object(web_measure, "capture_web", side_effect=fake_capture):
                self.assertEqual(ui_review.main(command), 0)
            review = ui_review.load_review(out)
            self.assertEqual(review["pixel_comparison_region"]["compared_bbox"], [0, 0, 100, 80])
            self.assertEqual(review["pixel_comparison_region"]["design_unpaired"], [[0, 80, 100, 40]])
            self.assertEqual([f["kind"] for f in review["findings"]], ["像素差异候选", "网页测量候选"])
            self.assertTrue(all(f["status"] == "待确认" for f in review["findings"]))
            self.assertEqual(review["review_status"], ui_review.PENDING_ELEMENT_REVIEW)
            self.assertEqual(review["issues"], [])
            self.assertEqual(review["asset_review"]["scopes"][0]["source_status"], "unavailable")
            self.assertFalse(list(out.rglob("*.xlsx")))
            with Image.open(out / "difference-candidates.png") as heat:
                self.assertEqual(heat.size, (100, 80))
            with self.assertRaisesRegex(ValueError, "尚未逐项核验"):
                validate_candidate_review(review)
            review["candidate_review"] = [
                {"candidate_id": review["findings"][0]["id"], "result": "确认无差异", "note": "合成复核记录"},
            ]
            with self.assertRaisesRegex(ValueError, review["findings"][1]["id"]):
                validate_candidate_review(review)


class DesignRoutingTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.output = self.root / "out"
        self.reference = self.root / "design.png"
        self.options = [
            "compare-web", "--url", "http://localhost:9000", "--viewport", "100x80",
            "--mode", "rem", "--out", str(self.output),
        ]
        self.link = ["--figma", "https://www.figma.com/design/abc/mock?node-id=1-1"]

    @staticmethod
    def capture(args, viewport, specs, png):
        image = Image.new("RGB", (200, 160), "white")
        ImageDraw.Draw(image).rectangle((20, 30, 99, 89), fill="black")
        image.save(png)
        return {
            "css_size": [100, 80], "viewport": [100, 80], "screenshot_size": [200, 160],
            "device_pixel_ratio": 2, "nodes": {"#card": {"box": [10, 15, 40, 30]}},
        }

    def read_trace(self):
        return json.loads((self.output / web_design.TRACE).read_text())

    def args(self, *flags):
        return ui_review.build_parser().parse_args(self.options + list(flags))

    def finish_review(self, review):
        finding = review["findings"][0]
        scope = review["asset_review"]["scopes"][0]["scope"]
        review["issues"] = [{"id": "WEB-1", "device": "PC", "description": "目标区域填充颜色与设计不同",
                             "priority": "P1"}]
        review["coverage"] = [{
            "scope": scope, "node_id": "manual-1", "result": "差异", "issue_id": "WEB-1",
            "note": "已核对截图中该区域的填充颜色。",
            "design": {"image": review["design"]["original"], "bbox": [0, 0, 20, 20]},
            "actual": {"image": review["device_image"]["original"], "bbox": [20, 30, 20, 20]},
        }]
        review["candidate_review"] = [{"candidate_id": finding["id"], "result": "登记问题",
                                       "issue_id": "WEB-1", "note": "两张原图可见填充色差异。"}]
        for row in review["reverse_review"]:
            row.update(result="已复核", note="检查此区段，已登记可见差异。")
        path = self.output / "review.json"
        path.write_text(json.dumps(review))
        return path

    def test_rest_failure_is_recorded_and_image_only_can_export_confirmed_issues_as_partial(self):
        Image.new("RGB", (200, 160), "white").save(self.reference)
        unavailable = ValueError("模拟 REST 权限不足。")
        with patch.object(web_measure, "capture_web", side_effect=self.capture) as browser, patch.object(
            web_figma.figma, "FigmaREST", side_effect=unavailable
        ) as client:
            with self.assertRaisesRegex(ValueError, "MCP"):
                ui_review.prepare_web_session(self.args(*self.link))
            self.assertEqual(self.read_trace()["status"], "needs-design")
            browser.assert_not_called()
            review = ui_review.prepare_web_session(self.args(*self.link, "--design", str(self.reference)))
            self.assertEqual(client.call_count, 2)
        trace = self.read_trace()
        self.assertEqual(trace["used"]["source"], "local-image")
        self.assertEqual(trace["attempts"][0], {"source": "rest", "status": "failed", "reason": str(unavailable)})
        self.assertTrue(review["unverified"])
        review["review_status"] = "已验收"
        with self.assertRaisesRegex(ValueError, "部分验收"):
            ui_review.export_final_report(self.finish_review(review))
        review["review_status"] = "部分验收"
        report = ui_review.export_final_report(self.finish_review(review))
        workbook = load_workbook(report)
        try:
            self.assertEqual(workbook.sheetnames, ["验收问题"])
            self.assertIn("填充颜色", workbook.active["C2"].value)
        finally:
            workbook.close()

    def test_component_routes_to_mcp_and_retains_full_screenshot_coordinates(self):
        Image.new("RGB", (80, 60), "white").save(self.reference)
        flags = [*self.link, "--scope", "component", "--component-selector", "#card"]
        evidence = self.root / "evidence.json"
        evidence.write_text(json.dumps({"source": "mcp", "frame_id": "1:1", "reference": "design.png"}))
        with patch.object(web_measure, "capture_web", side_effect=self.capture) as browser, patch.object(
            web_figma.figma, "FigmaREST", side_effect=AssertionError("unexpected REST")
        ) as client:
            with self.assertRaisesRegex(ValueError, "Figma MCP"):
                ui_review.prepare_web_session(self.args(*flags))
            browser.assert_not_called()
            self.assertEqual(self.read_trace()["preferred"], "mcp")
            review = ui_review.prepare_web_session(self.args(*flags, "--design-evidence", str(evidence)))
            client.assert_not_called()
        self.assertEqual(self.read_trace()["used"]["source"], "mcp")
        self.assertEqual(review["device_image"]["size"], [80, 60])
        self.assertEqual(review["reverse_review"][0]["evidence"]["bbox"], [20, 30, 80, 60])
        self.assertEqual(review["findings"][0]["actual_evidence"]["bbox"], [20, 30, 80, 60])
        review["review_status"] = "部分验收"
        path = self.finish_review(review)
        review["coverage"][0]["actual"]["bbox"] = [0, 0, 20, 20]
        path.write_text(json.dumps(review))
        with self.assertRaisesRegex(ValueError, "超出本轮组件范围"):
            ui_review.export_final_report(path)

    def test_verified_alternative_tree_can_supply_full_coverage_without_rest(self):
        Image.new("RGB", (200, 160), "white").save(self.reference)
        evidence = self.root / "evidence.json"
        tree = self.root / "tree.json"
        tree.write_text(json.dumps(page_tree()))
        evidence.write_text(json.dumps({"source": "figma-ui", "frame_id": "1:1",
                                        "reference": "design.png", "snapshot": "tree.json"}))
        with patch.object(web_measure, "capture_web", side_effect=self.capture), patch.object(
            web_figma.figma, "FigmaREST", side_effect=ValueError("模拟无法连接")
        ) as client:
            review = ui_review.prepare_web_session(self.args(*self.link, "--design-evidence", str(evidence)))
            client.assert_called_once()
        self.assertNotIn("unverified", review)
        self.assertIn("1:2", {row["node_id"] for row in review["coverage"]})
        self.assertEqual(review["asset_review"]["scopes"][0]["source_status"], "scanned")
        self.assertEqual(self.read_trace()["used"]["source"], "figma-ui")
        # Bound the selected tree to this capture so replacement cannot drop nodes.
        trace = dict(review)
        trace.pop("web_review_origin")
        ledger_path = self.output / ui_review.web_review.LEDGER
        contents = ledger_path.read_bytes()
        ledger_path.unlink()
        with self.assertRaisesRegex(ValueError, "原始记录"):
            ui_review.web_review.validate_export(trace, self.output)
        ledger_path.write_bytes(contents)
        tree_copy = self.output / web_design.ALT_TREE
        tree_copy.write_text(json.dumps({}))
        with self.assertRaisesRegex(ValueError, "图层树已变化"):
            ui_review.web_review.validate_export(review, self.output)
        tree_copy.write_bytes(tree.read_bytes())

        check, = review["asset_review"]["scopes"][0]["checks"]
        asset = self.root / "icon.png"
        used = self.root / "used-icon.png"
        Image.new("RGB", (20, 20), "white").save(asset)
        used.write_bytes(asset.read_bytes())
        check.update(result="whole", design_asset=str(asset), used_asset=str(used), usage="合成测试的原切图")
        forward = review["coverage"]
        self.finish_review(review)
        issue = review["coverage"][0]
        for row in forward:
            row.update(result="通过", note="合成测试中已检查对应区域。", actual=issue["actual"])
            if row["node_id"] == "1:2":
                row.update(result="差异", issue_id="WEB-1")
        review.update(review_status="已验收", coverage=forward)
        path = self.output / "review.json"
        path.write_text(json.dumps(review))
        self.assertEqual(ui_review.export_final_report(path).name, "验收问题.xlsx")


if __name__ == "__main__":
    unittest.main()
