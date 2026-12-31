import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import device_review
import review_evidence


class ReviewEvidenceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for source, size in (("design.png", (200, 1830)), ("actual.png", (200, 1830))):
            Image.new("RGB", size, "white").save(self.root / source)
        self.review = {
            "page": "示例页", "design": {"original": "design.png"},
            "device_image": {"original": "actual.png"}, "coverage": [], "issues": [], "findings": [],
            "asset_review": {"scopes": [{"scope": "示例页", "source_status": "unavailable"}]},
        }

    def test_default_device_queue_includes_low_contrast_detail_and_unpaired_tail(self):
        with Image.open(self.root / "actual.png") as original:
            actual = original.copy()
        # Area and contrast both below ordinary pixel candidate thresholds, plus a tail outside the overlap.
        drawn = ImageDraw.Draw(actual)
        drawn.line((10, 898, 28, 898), fill=(235, 235, 235))
        drawn.rectangle((20, 1800, 29, 1810), fill="black")
        actual.save(self.root / "actual.png")
        out = self.root / "session"
        self.assertEqual(device_review.main([
            "--design", str(self.root / "design.png"), "--device", str(self.root / "actual.png"),
            "--design-y", "50", "--page", "示例页", "--device-name", "安卓",
            "--mode", "rem", "--out", str(out),
        ]), 0)
        draft = json.loads((out / "review.json").read_bytes())
        self.assertEqual(draft["findings"], [])
        self.assertEqual(draft["issues"], [])
        self.assertEqual(draft["review_status"], "待逐项验收")
        sidecar = json.loads((out / draft["review_evidence"]["path"]).read_bytes())
        font = sidecar["font_evidence"]
        self.assertEqual(font["actual_status"]["status"], "screenshot_only")
        self.assertEqual(font["design_status"], "image_only")
        self.assertEqual(font["design_text"], [])
        self.assertEqual(sidecar["design_to_actual"]["bands"][0]["region"]["bbox"], [0, 50, 200, 900])
        reverse = sidecar["actual_to_design"]
        self.assertEqual(reverse[-1]["region"]["bbox"][-2:], [200, 158])
        self.assertEqual(reverse[-2]["status"], "待复核")
        self.assertTrue(all(any(y0 <= y < y0 + height for _, y0, _, height in
                                (item["region"]["bbox"] for item in reverse)) for y in (898, 1800)))

    def test_design_text_overrides_assets_and_css_runtime_are_separate(self):
        def node(name, kind, x, y, w=20, h=10, **fields):
            return dict(id=name, type=kind, absoluteBoundingBox=dict(x=x, y=y, width=w, height=h), **fields)

        text = dict(characters="中文", style={"fontFamily": "Design Sans", "fontWeight": 400},
                    characterStyleOverrides=[0, 2], styleOverrideTable={"2": {"fontWeight": 700}})
        tree = {
            "type": "CANVAS", "id": "0:1", "children": [
                node("1:1", "FRAME", 0, 0, 100, 915, children=[
                    node("1:2", "TEXT", 2, 4, **text),
                    node("1:3", "FRAME", 40, 5, exportSettings=[{"format": "PNG"}], children=[
                        node("1:4", "TEXT", 41, 6, **text)]),
                    node("1:5", "TEXT", 70, 33, **text),
                    node("1:6", "TEXT", 2, 200, **text),
                ]),
                node("1:7", "SLICE", 68, 32, 25, 15),
            ],
        }
        (self.root / "page.json").write_text(json.dumps(tree), encoding="utf-8")
        self.review["asset_review"]["scopes"][0].update(source_status="scanned", snapshot="page.json", frame_id="1:1")
        self.review["coverage"] = [
            dict(node_id=key, name=key, matching="tagged", selector="#paragraph")
            for key in ("1:1", "1:2", "1:3", "1:4", "1:5", "1:6", "1:7")
        ]
        self.review["web_capture"] = {
            "screenshot_pixels_per_css_pixel": 2,
            "component_bbox": [0, 0, 80, 60],
            "tagged": [{"node_id": "1:2"}, {"node_id": "1:6"}, {"node_id": "1:6"}],
        }
        platform = [{"familyName": "Fallback", "postScriptName": "Fallback-Regular", "isCustomFont": False, "glyphCount": 2}]
        available = dict(node_id="1-2", selector="#paragraph", box=[2, 4, 20, 10], computed={"fontFamily": "Design Sans"},
                         direct_text_only=True, fonts=platform, status="available")
        ambiguous = dict(available, node_id="1:6", selector="#duplicate")
        outside = dict(available, node_id=None, selector="#outside", box=[45, 100, 10, 10])
        plan = review_evidence.build(self.review, self.root, {"status": "available", "rows": [available, ambiguous, outside]})
        font = plan["font_evidence"]
        self.assertEqual(font["design_status"], "figma_tree")
        self.assertEqual([row["node_id"] for row in font["design_text"]], ["1:2", "1:6"])
        row, duplicate = font["design_text"]
        self.assertEqual(row["override_runs"], [{"start": 1, "end": 2, "override": {"fontWeight": 700}}])
        self.assertEqual(row["web_selector"], "#paragraph")
        self.assertNotIn("web_selector", duplicate)
        self.assertEqual(len(font["web_text"]), 2)
        observed = font["web_text"][0]
        self.assertEqual(observed["computed"]["fontFamily"], "Design Sans")
        self.assertEqual(observed["fonts"], platform)
        self.assertEqual(observed["font_file"], "未确认")
        self.assertEqual(observed["actual"]["bbox"], [4, 8, 40, 20])
        self.assertEqual(plan["actual_to_design"][0]["region"]["bbox"], [0, 0, 80, 60])
        self.assertEqual([x["node_id"] for x in plan["design_to_actual"]["nodes"] if x["kind"] == "MARKED_ASSET"],
                         ["1:3", "1:7"])

    def test_auxiliary_failure_does_not_destroy_existing_evidence(self):
        with patch.object(review_evidence, "build", side_effect=OSError("simulated")):
            review_evidence.save(self.review, self.root)
        self.assertEqual(self.review["review_evidence"]["status"], "unavailable")
        self.assertFalse((self.root / review_evidence.EVIDENCE).exists())
        self.assertEqual(self.review["issues"], [])
        self.assertTrue((self.root / "design.png").is_file())

    @unittest.skipUnless(shutil.which("node"), "Node.js required for the optional browser capture")
    def test_browser_reports_runtime_fonts_or_falls_back_without_claiming_actual(self):
        module = (Path(review_evidence.__file__).parent / "review_fonts.mjs").as_uri()
        code = f"import {{collectRenderedFonts}} from {json.dumps(module)};\n" + """
        import assert from 'node:assert/strict';
        const url = 'http://local.test';
        const rows = [{ selector: 'p', computed: { fontFamily: 'Declared' } }];
        const fonts = [{ familyName: 'Rendered', postScriptName: 'Rendered-Regular', glyphCount: 4 }];
        const fake = (send, evaluate = async () => rows) => ({
          url: () => url, evaluate,
          context: () => ({ newCDPSession: async () => ({ send, detach: async () => {} }) }),
        });
        const send = async command => ({
          'DOM.getDocument': {root: {nodeId: 4}}, 'DOM.querySelector': {nodeId: 5},
          'CSS.getPlatformFontsForNode': {fonts},
        })[command];
        const success = await collectRenderedFonts(fake(send), rows, null, url);
        assert.deepEqual(success.rows[0].fonts, fonts);
        assert.equal(success.rows[0].computed.fontFamily, 'Declared');
        const broken = await collectRenderedFonts(fake(async () => { throw Error('unsupported'); }), rows, null, url);
        assert.equal(broken.status, 'unavailable');
        assert.equal(broken.rows[0].fonts, undefined);
        const changed = await collectRenderedFonts(fake(send, async () => []), rows, null, url);
        assert.equal(changed.status, 'unavailable');
        assert.equal(changed.rows.length, 0);
        const timeout = await collectRenderedFonts(fake(() => new Promise(() => {})), rows, null, url, 5);
        assert.equal(timeout.status, 'unavailable');
        assert.match(timeout.reason, /超时/);
        """
        subprocess.run(["node", "--input-type=module", "-e", code], check=True, timeout=10)


if __name__ == "__main__":
    unittest.main()
