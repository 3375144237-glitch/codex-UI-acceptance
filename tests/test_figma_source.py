import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import figma_source


def page_tree():
    return {
        "id": "0:1", "name": "Page 1", "type": "CANVAS", "measurements": [
            {"start": {"nodeId": "1:1"}, "end": {"nodeId": "1:3"}, "value": 8},
        ], "children": [
            {"id": "1:1", "name": "Target", "type": "FRAME",
             "absoluteBoundingBox": {"x": 0, "y": 0, "width": 100, "height": 80},
             "children": [
                 {"id": "1:2", "name": "Icon", "type": "GROUP",
                  "absoluteBoundingBox": {"x": 4, "y": 4, "width": 20, "height": 20},
                  "exportSettings": [
                      {"format": "PNG", "constraint": {"type": "SCALE", "value": 1}},
                      {"format": "PNG", "constraint": {"type": "SCALE", "value": 2}},
                  ]},
                 {"id": "1:3", "name": "Label", "type": "TEXT",
                  "absoluteBoundingBox": {"x": 30, "y": 4, "width": 40, "height": 20},
                  "annotations": [{"label": "Use 8px gap"}]},
             ]},
        ],
    }


class FakeFigmaREST:
    def __init__(self):
        self.calls = []

    def get(self, path, **params):
        self.calls.append((path, params))
        if path == "files/abc/nodes":
            return {"version": "42", "nodes": {"0:1": {"document": page_tree()}}}
        if path == "images/abc":
            return {"images": {nid: f"https://images.example/{nid}" for nid in params["ids"].split(",")}}
        raise AssertionError(path)

    def download(self, url):
        size = (200, 160) if url.endswith("1:1") else (40, 40) if url.endswith("1:2") else (20, 20)
        image = Image.new("RGBA", size, (30, 40, 50, 255))
        from io import BytesIO
        buffer = BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue()


class FigmaSourceTests(unittest.TestCase):
    def test_parse_file_key_version_and_branch_url(self):
        self.assertEqual(figma_source.parse_file("abc", None), ("abc", None))
        self.assertEqual(
            figma_source.parse_file("https://www.figma.com/design/abc/mock?version-id=42", None),
            ("abc", "42"),
        )
        self.assertEqual(
            figma_source.parse_file("https://www.figma.com/design/abc/mock?branch-id=def", None),
            ("def", None),
        )
        with self.assertRaises(ValueError):
            figma_source.parse_file("http://figma.com/design/abc/mock", None)

    def test_node_id_normalizes_figma_links(self):
        self.assertEqual(figma_source.node_id("12-34"), "12:34")
        self.assertEqual(figma_source.node_id("I12:34;56:78"), "I12:34;56:78")
        with self.assertRaises(ValueError):
            figma_source.node_id("abc")

    def test_fetch_pins_page_render_and_export_to_one_version(self):
        client = FakeFigmaREST()
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "snapshot"
            manifest, ready = figma_source.fetch_design(
                client, "abc", "0-1", ["1-1"], out, version="42", asset_ids=["1-2"], asset_indices={"1:2": 1}
            )
            self.assertTrue(ready)
            self.assertEqual(manifest["version"], "42")
            self.assertEqual(manifest["scopes"][0]["measurements"]["status"], "read")
            self.assertEqual(manifest["scopes"][0]["measurements"]["entries"][0]["value"], 8)
            self.assertEqual(manifest["scopes"][0]["annotations"]["status"], "read")
            self.assertEqual(manifest["assets"][0]["status"], "downloaded")
            self.assertEqual(manifest["assets"][0]["export_index"], 1)
            self.assertEqual(manifest["snapshot_sha256"], hashlib.sha256((out / "figma-page.json").read_bytes()).hexdigest())
            self.assertEqual((out / "references/1-1@2x.png").is_file(), True)
            self.assertEqual(len([call for call in client.calls if call[0] == "images/abc"]), 2)

            cached, cached_ready = figma_source.fetch_design(
                None, "abc", "0:1", ["1:1"], out, version="42", offline=True,
                asset_ids=["1:2"], asset_indices={"1:2": 1}
            )
            self.assertTrue(cached_ready)
            self.assertEqual(cached["version"], "42")

    def test_fetch_rejects_unlisted_assets_and_snapshot_tampering(self):
        client = FakeFigmaREST()
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "snapshot"
            with self.assertRaisesRegex(ValueError, "不在目标画板"):
                figma_source.fetch_design(client, "abc", "0:1", ["1:1"], out, asset_ids=["9:9"])
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "snapshot"
            figma_source.fetch_design(client, "abc", "0:1", ["1:1"], out)
            (out / "figma-page.json").write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "快照已变化"):
                figma_source.fetch_design(None, "abc", "0:1", ["1:1"], out, offline=True)

    def test_scope_does_not_claim_annotations_read_from_unrelated_nodes(self):
        page = page_tree()
        page["children"].append({
            "id": "2:1", "type": "FRAME", "absoluteBoundingBox": {"x": 200, "y": 0, "width": 10, "height": 10},
            "annotations": [{"label": "unrelated"}],
        })
        scope, _, _ = figma_source._describe_scope(page, "1:1")
        self.assertEqual(scope["annotations"]["status"], "read")
        self.assertEqual([row["node_id"] for row in scope["annotations"]["entries"]], ["1:3"])

    def test_scope_marks_annotations_unreturned_when_target_has_no_field(self):
        page = page_tree()
        del page["children"][0]["children"][1]["annotations"]
        scope, _, _ = figma_source._describe_scope(page, "1:1")
        self.assertEqual(scope["annotations"]["status"], "not_returned")


if __name__ == "__main__":
    unittest.main()
