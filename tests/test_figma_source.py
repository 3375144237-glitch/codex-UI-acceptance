import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import figma_source


def page_tree():
    return {
        "id": "0:1", "name": "Page 1", "type": "CANVAS", "measurements": [
            {"id": "measurement-1", "start": {"nodeId": "1:2", "side": "RIGHT"},
             "end": {"nodeId": "1:3", "side": "LEFT"},
             "offset": {"type": "INNER", "relative": 0.5}, "freeText": "8"},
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
                  "absoluteBoundingBox": {"x": 32, "y": 4, "width": 40, "height": 20},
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

    def test_branch_path_and_explicit_version_must_be_consistent(self):
        self.assertEqual(figma_source.parse_file(
            "https://www.figma.com/design/abc/branch/def/file-name?version-id=42", "42"
        ), ("def", "42"))
        for url, version in [
            ("https://www.figma.com/design/abc/branch", None),
            ("https://www.figma.com/design/abc/branch/def/name?branch-id=xyz", None),
            ("https://www.figma.com/design/abc/name?version-id=42", "43"),
            ("https://figma.com.evil.example/design/abc/name", None),
        ]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                figma_source.parse_file(url, version)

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
            self.assertEqual(manifest["scopes"][0]["measurements"]["entries"][0]["freeText"], "8")
            self.assertEqual(manifest["scopes"][0]["measurements"]["entries"][0]["offset"]["type"], "INNER")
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

    def test_unresolved_measurement_is_preserved_for_scope_confirmation(self):
        page = page_tree()
        unknown = {"start": {"nodeId": "9:9"}, "end": {"nodeId": "9:8"}}
        page["measurements"].append(unknown)
        scope, _, _ = figma_source._describe_scope(page, "1:1")
        self.assertEqual(scope["measurements"]["status"], "needs_scope_confirmation")
        self.assertEqual(scope["measurements"]["unresolved_entries"], [unknown])

    def test_missing_measurement_field_does_not_mean_no_measurements(self):
        page = page_tree()
        del page["measurements"]
        scope, _, _ = figma_source._describe_scope(page, "1:1")
        self.assertEqual(scope["measurements"]["status"], "not_returned")


class CacheAndFailureTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name) / "snapshot"
        self.client = FakeFigmaREST()

    def fetch(self, client=None, **options):
        return figma_source.fetch_design(client or self.client, "abc", "0:1", ["1:1"], self.out, **options)

    def test_second_online_fetch_uses_cache_without_requests(self):
        self.fetch(asset_ids=["1:2"])
        calls = list(self.client.calls)
        self.fetch(asset_ids=["1:2"])
        self.assertEqual(self.client.calls, calls)

    def test_truncated_page_rebuilds_complete_tree_at_one_version(self):
        full = page_tree()
        frame = full["children"][0]
        leaves = {child["id"]: child for child in frame["children"]}
        seen = []

        def get(path, ids, version=None, depth=None):
            seen.append((ids, version, depth))
            if ids in {"0:1", "1:1"} and depth is None:
                raise figma_source.IncompleteResponse("synthetic truncation")
            if ids == "0:1":
                nodes = {ids: {**full, "children": [{"id": "1:1"}]}}
            elif ids == "1:1":
                nodes = {ids: {**frame, "children": [{"id": key} for key in leaves]}}
            else:
                nodes = {key: leaves[key] for key in ids.split(",")}
            return {"version": "42", "nodes": {key: {"document": node} for key, node in nodes.items()}}

        canvas, version = figma_source._read_page(Mock(get=get), "abc", "0:1", None)
        self.assertEqual(canvas, full)
        self.assertEqual(version, "42")
        self.assertTrue(all(version == "42" for _, version, _ in seen[2:]))

    def test_corrupt_render_is_missing_offline_and_redownloaded_online(self):
        self.fetch()
        reference = self.out / "references/1-1@2x.png"
        reference.write_bytes(b"damaged")
        _, ready = self.fetch(offline=True)
        self.assertFalse(ready)
        self.client.calls.clear()
        _, ready = self.fetch()
        self.assertTrue(ready)
        self.assertEqual([path for path, _ in self.client.calls], ["images/abc"])

    def test_download_failure_keeps_versioned_snapshot_for_retry(self):
        with patch.object(self.client, "download", side_effect=ValueError("simulated interruption")):
            with self.assertRaisesRegex(ValueError, "interruption"):
                self.fetch()
        saved = json.loads((self.out / "manifest.json").read_text())
        self.assertEqual(saved["version"], "42")
        self.assertFalse((self.out / ".fetch.lock").exists())
        self.client.calls.clear()
        _, ready = self.fetch()
        self.assertTrue(ready)
        self.assertEqual([path for path, _ in self.client.calls], ["images/abc"])
        self.assertEqual(self.client.calls[0][1]["version"], "42")

    def test_null_render_remains_incomplete(self):
        get = self.client.get
        def null_image(path, **params):
            if path == "images/abc":
                return {"images": {"1:1": None}}
            return get(path, **params)
        with patch.object(self.client, "get", side_effect=null_image):
            manifest, ready = self.fetch()
        self.assertFalse(ready)
        self.assertEqual(manifest["scopes"][0]["reference"]["status"], "needs_native_export")
        self.assertEqual(manifest["review_status"], "not_reviewed")

    def test_wrong_render_size_requires_native_export(self):
        data = io.BytesIO()
        Image.new("RGB", (100, 80)).save(data, format="PNG")
        with patch.object(self.client, "download", return_value=data.getvalue()):
            manifest, ready = self.fetch()
        self.assertFalse(ready)
        self.assertEqual(manifest["scopes"][0]["reference"]["size"], [100, 80])

    def test_different_version_and_busy_directory_are_rejected(self):
        self.fetch()
        with self.assertRaisesRegex(ValueError, "版本不匹配"):
            self.fetch(version="43")
        lock = self.out / ".fetch.lock"
        lock.write_text("123\n")
        with self.assertRaisesRegex(ValueError, "正在写入"):
            self.fetch()
        self.assertTrue(lock.exists())

    def test_offline_without_snapshot_does_not_create_directory(self):
        with self.assertRaisesRegex(ValueError, "离线模式找不到"):
            self.fetch(offline=True)
        self.assertFalse(self.out.exists())

    def test_scale_settings_that_rest_cannot_reproduce_are_not_changed(self):
        node = {"id": "1:2", "exportSettings": [
            {"format": "PNG", "constraint": {"type": "WIDTH", "value": 100}},
        ]}
        self.assertEqual(figma_source._asset_preset(node, ["PNG"]), (0, "PNG", None))
        with self.assertRaisesRegex(ValueError, "序号"):
            figma_source._asset_preset(node, ["PNG"], 1)

    def test_assets_are_batched_by_matching_format_and_scale(self):
        page = page_tree()
        page["children"][0]["children"][0]["exportSettings"] = [
            {"format": "PNG", "constraint": {"type": "SCALE", "value": 1}},
        ]
        page["children"][0]["children"].extend([
            {"id": f"2:{index}", "type": "RECTANGLE", "exportSettings": [
                {"format": "PNG", "constraint": {"type": "SCALE", "value": 1}},
            ]} for index in range(1, 53)
        ])
        get = self.client.get
        def populated_page(path, **params):
            if path.endswith("/nodes"):
                return {"version": "42", "nodes": {"0:1": {"document": page}}}
            return get(path, **params)
        ids = ["1:2", *[f"2:{index}" for index in range(1, 53)]]
        with patch.object(self.client, "get", side_effect=populated_page):
            _, ready = self.fetch(asset_ids=ids)
        self.assertTrue(ready)
        batch_sizes = [len(params["ids"].split(",")) for path, params in self.client.calls if path == "images/abc"]
        self.assertEqual(batch_sizes, [1, 50, 3])


class TransportAndCLITests(unittest.TestCase):
    def test_api_token_is_only_sent_to_api_host(self):
        client = figma_source.FigmaREST()
        seen = []
        def read(request, label):
            seen.append(request)
            return b'{"version": "42"}'
        with patch.dict("os.environ", {"FIGMA_TOKEN": "synthetic-token"}), patch.object(client, "_read", side_effect=read):
            client.get("files/abc", version="42", depth=1)
            client.download("https://images.example/render?signature=synthetic")
        self.assertEqual(seen[0].get_header("X-figma-token"), "synthetic-token")
        self.assertIsNone(seen[1].get_header("X-figma-token"))
        self.assertEqual(parse_qs(urlsplit(seen[0].full_url).query)["version"], ["42"])

    def test_http_errors_hide_response_body_and_signed_url(self):
        for code in (401, 403, 429, 500):
            with self.subTest(code=code):
                client = figma_source.FigmaREST()
                client.token = "synthetic-token"
                error = HTTPError("https://images.example/?secret=synthetic", code, "secret=synthetic", {"Retry-After": "30"}, io.BytesIO(b"private response"))
                client.opener = Mock()
                client.opener.open.side_effect = error
                with self.assertRaises(ValueError) as result:
                    client.get("files/abc")
                self.assertIn(str(code), str(result.exception))
                self.assertNotIn("synthetic", str(result.exception))
                self.assertNotIn("private response", str(result.exception))
                if code == 429:
                    self.assertIn("30", str(result.exception))

    def test_connection_failures_and_invalid_json_have_clear_errors(self):
        client = figma_source.FigmaREST()
        client.token = "synthetic-token"
        client.opener = Mock()
        client.opener.open.side_effect = URLError("private details")
        with self.assertRaisesRegex(ValueError, "无法连接"):
            client.get("files/abc")
        with patch.object(client, "_read", return_value=b"not json"):
            with self.assertRaisesRegex(ValueError, "无效的 JSON"):
                client.get("files/abc")

    def test_missing_token_and_insecure_image_url_are_rejected(self):
        client = figma_source.FigmaREST()
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaisesRegex(ValueError, "未找到"):
                client.get("files/abc")
        for url in ["http://images.example/x", "https://user:pass@images.example/x"]:
            with self.assertRaisesRegex(ValueError, "下载地址"):
                client.download(url)

    def test_keychain_uses_explicit_account_and_does_not_print_token(self):
        client = figma_source.FigmaREST("test-service", "test-account")
        with patch.object(figma_source.sys, "platform", "darwin"), patch.object(figma_source.subprocess, "run") as run:
            run.return_value = Mock(returncode=0, stdout="synthetic-token\n")
            self.assertEqual(client._token(), "synthetic-token")
            self.assertEqual(run.call_args.args[0], ["security", "find-generic-password", "-a", "test-account", "-s", "test-service", "-w"])

    def test_pages_reads_only_page_depth_and_preserves_version(self):
        client = Mock()
        client.get.return_value = {"version": "42", "document": {"children": [page_tree()]}}
        data = figma_source.list_pages(client, "abc", "42")
        client.get.assert_called_once_with("files/abc", depth=1, version="42")
        self.assertEqual(data["pages"], [{"id": "0:1", "name": "Page 1"}])

    def test_cli_offline_works_without_constructing_rest_client(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "snapshot"
            figma_source.fetch_design(FakeFigmaREST(), "abc", "0:1", ["1:1"], out)
            with patch.object(figma_source, "FigmaREST", side_effect=AssertionError("offline accessed API")), patch("sys.stdout", new_callable=io.StringIO) as stdout:
                code = figma_source.main([
                    "fetch", "--file", "abc", "--page-id", "0:1", "--frame-id", "1:1",
                    "--out", str(out), "--offline",
                ])
            self.assertEqual(code, 0)
            self.assertTrue(json.loads(stdout.getvalue())["ready"])


if __name__ == "__main__":
    unittest.main()
