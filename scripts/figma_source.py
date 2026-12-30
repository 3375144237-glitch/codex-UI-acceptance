"""Read and cache original Figma review inputs. Never invoke MCP or write to Figma."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from http.client import IncompleteRead
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

if __package__:
    from .asset_review import _verify_asset_format, find_asset_markers, index_canvas
else:
    from asset_review import _verify_asset_format, find_asset_markers, index_canvas

from PIL import Image


API = "https://api.figma.com/v1"
BATCH_SIZE = 50
FORMAT_EXT = {"PNG": "png", "JPG": "jpg", "SVG": "svg", "PDF": "pdf"}
KEY = re.compile(r"[A-Za-z0-9]+\Z")
NODE_ID = re.compile(r"(?:I)?\d+:\d+(?:;\d+:\d+)*\Z")
VERSION = re.compile(r"\d+\Z")


def parse_file(value, version):
    if KEY.fullmatch(value):
        key = value
    else:
        url = urlsplit(value)
        parts = url.path.strip("/").split("/")
        if (url.scheme != "https" or url.netloc not in {"www.figma.com", "figma.com"}
                or len(parts) < 2 or parts[0] not in {"design", "file", "proto"}):
            raise ValueError("请输入 Figma 文件 key 或 HTTPS 设计链接。")
        query = parse_qs(url.query)
        key = parts[1]
        if len(parts) >= 3 and parts[2] == "branch":
            if len(parts) < 4:
                raise ValueError("Figma 分支链接缺少分支 key。")
            key = parts[3]
        branch_key = query.get("branch-id", [None])[0]
        if branch_key:
            if key != parts[1] and branch_key != key:
                raise ValueError("链接中的分支 key 不一致。")
            key = branch_key
        link_version = query.get("version-id", [None])[0]
        if link_version and version and link_version != version:
            raise ValueError("链接版本与 --version 不一致。")
        version = version or link_version
    if not KEY.fullmatch(key) or (version is not None and not VERSION.fullmatch(version)):
        raise ValueError("Figma 文件 key 或版本 ID 格式无效。")
    return key, version


def node_id(value):
    normalized = value.replace("-", ":")
    if not NODE_ID.fullmatch(normalized):
        raise ValueError(f"无效的 Figma 节点 ID：{value}")
    return normalized


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class IncompleteResponse(ValueError):
    pass


class FigmaREST:
    def __init__(self, keychain_service=None, keychain_account=None):
        self.keychain_service = keychain_service
        self.keychain_account = keychain_account
        self.opener = build_opener(NoRedirect())
        self.token = None

    def _token(self):
        if self.token:
            return self.token
        if self.keychain_service:
            if sys.platform != "darwin":
                raise ValueError("钥匙串仅适用于 macOS。其他环境请使用 FIGMA_TOKEN。")
            try:
                command = ["security", "find-generic-password"]
                if self.keychain_account:
                    command.extend(["-a", self.keychain_account])
                command.extend(["-s", self.keychain_service, "-w"])
                result = subprocess.run(
                    command,
                    capture_output=True, text=True, timeout=15, check=False,
                )
            except subprocess.TimeoutExpired:
                raise ValueError("读取 macOS 钥匙串超时。") from None
            self.token = result.stdout.strip() if result.returncode == 0 else ""
        else:
            self.token = os.environ.get("FIGMA_TOKEN", "").strip()
        if not self.token:
            raise ValueError("未找到 Figma 令牌。请设置 FIGMA_TOKEN 或指定可用的 macOS 钥匙串服务。")
        return self.token

    def _read(self, request, label):
        try:
            with self.opener.open(request, timeout=45) as response:
                return response.read()
        except HTTPError as error:
            try:
                if error.code == 429:
                    delay = (error.headers or {}).get("Retry-After", "")
                    hint = f"建议等待 {delay} 秒后" if re.fullmatch(r"[0-9]{1,8}", delay) else "请稍后"
                    raise ValueError(f"{label}触发 Figma REST 限流（429）。{hint}用同一目录重试。") from None
                message = " 请检查文件权限与令牌授权。" if error.code in {401, 403, 404} else ""
                raise ValueError(f"{label}请求失败（HTTP {error.code}）。{message}") from None
            finally:
                error.close()
        except IncompleteRead:
            raise IncompleteResponse(f"{label}响应中途截断。") from None
        except (URLError, TimeoutError):
            raise ValueError(f"{label}请求超时或无法连接。") from None

    def get(self, path, **params):
        query = urlencode({key: value for key, value in params.items() if value is not None})
        request = Request(f"{API}/{path}?{query}")
        request.add_unredirected_header("X-Figma-Token", self._token())
        data = self._read(request, "Figma REST")
        try:
            result = json.loads(data)
        except (ValueError, UnicodeError):
            raise ValueError("Figma REST 返回了无效的 JSON。") from None
        if not isinstance(result, dict) or result.get("err") or result.get("error"):
            raise ValueError("Figma REST 返回错误数据。请核对输入、权限和版本。")
        return result

    def download(self, url):
        target = urlsplit(url)
        if target.scheme != "https" or not target.hostname or target.username is not None:
            raise ValueError("Figma 返回了无效的图片下载地址。")
        # Do not send the API token to the asset host or persist its signed URL.
        return self._read(Request(url), "Figma 图片")


def _write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        handle.write(content)
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _save_json(path, data):
    _write(path, (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


def _version(data, requested=None):
    version = data.get("version")
    if not isinstance(version, str) or not VERSION.fullmatch(version):
        raise ValueError("Figma 响应缺少有效版本，不能将设计与图片固定到同一版。")
    if requested is not None and requested != version:
        raise ValueError("Figma 响应版本与请求不一致。")
    return version


def list_pages(client, file_key, version):
    data = client.get(f"files/{file_key}", depth=1, version=version)
    pages = data.get("document", {}).get("children")
    if not isinstance(pages, list):
        raise ValueError("无法从 Figma 响应读取页面列表。")
    return {
        "file_key": file_key,
        "version": _version(data, version),
        "pages": [{"id": page["id"], "name": page["name"]} for page in pages if page.get("type") == "CANVAS"],
    }


def _read_page(client, key, page, version):
    def request(ids, depth=None):
        nonlocal version
        params = {"ids": ",".join(ids), "version": version}
        if depth is not None:
            params["depth"] = depth
        data = client.get(f"files/{key}/nodes", **params)
        version = _version(data, version)
        result = []
        for nid in ids:
            node = ((data.get("nodes") or {}).get(nid) or {}).get("document")
            if not isinstance(node, dict) or node.get("id") != nid:
                raise ValueError(f"Figma REST 未返回节点 {nid}，不能保存为完整页面树。")
            result.append(node)
        return result

    def subtree(ids):
        try:
            return request(ids)
        except IncompleteResponse:
            if len(ids) > 1:
                middle = len(ids) // 2
                return subtree(ids[:middle]) + subtree(ids[middle:])
            return [rebuild(ids[0])]

    def rebuild(nid):
        node, = request([nid], depth=1)
        children = [child["id"] for child in node.get("children", [])]
        if children:
            node["children"] = [child for start in range(0, len(children), 20)
                                for child in subtree(children[start:start + 20])]
        return node

    canvas, = subtree([page])
    return canvas, version


def _asset_preset(node, formats, selected=None):
    if selected is not None:
        if type(selected) is not int or not 0 <= selected < len(formats):
            raise ValueError(f"节点 {node['id']} 的导出设置序号 {selected} 无效。")
        index = selected
    else:
        index = formats.index("PNG") if "PNG" in formats else 0
    fmt = formats[index]
    settings = node.get("exportSettings") or [
        {"format": "PNG", "constraint": {"type": "SCALE", "value": 1}}
    ]
    setting = settings[index]
    constraint = setting.get("constraint") or {}
    scale = constraint.get("value")
    # The image endpoint has a scale parameter. Do not guess width/height presets
    # or silently discard format-specific settings.
    supported = (fmt in FORMAT_EXT and constraint.get("type") == "SCALE"
                 and type(scale) in {int, float} and 0.01 <= scale <= 4
                 and set(setting) <= {"format", "suffix", "constraint"})
    return index, fmt, scale if supported else None


def _describe_scope(canvas, frame):
    markers = find_asset_markers(canvas, frame)
    nodes, ancestry, visible = index_canvas(canvas, frame)
    scope = {frame, *ancestry[frame], *markers}
    scope.update(key for key in nodes if visible[key] and frame in ancestry[key])
    annotation_rows = [
        (nid, node) for nid, node in nodes.items()
        if nid in scope and isinstance(node.get("annotations"), list)
    ]
    annotations = [
        {"node_id": nid, "bounds": node.get("absoluteBoundingBox"), "entries": node["annotations"]}
        for nid, node in annotation_rows if node["annotations"]
    ]
    measures = canvas.get("measurements")
    measurements = []
    unresolved = []
    if isinstance(measures, list):
        for measure in measures:
            if not isinstance(measure, dict):
                unresolved.append(measure)
                continue
            endpoints = [(measure.get(end) or {}).get("nodeId") if isinstance(measure.get(end), dict)
                         else None for end in ("start", "end")]
            if not all(isinstance(n, str) and n in nodes for n in endpoints):
                unresolved.append(measure)
            if any(isinstance(n, str) and n in scope for n in endpoints):
                measurements.append(measure)
    return {
        "frame_id": frame,
        "name": nodes[frame].get("name"),
        "annotations": {
            "status": "read" if annotation_rows else "not_returned",
            "response_nodes": len(annotation_rows),
            "entries": annotations,
        },
        "measurements": {
            "status": ("needs_scope_confirmation" if unresolved else "read")
            if isinstance(measures, list) else "not_returned",
            "unresolved_page_entries": len(unresolved), "unresolved_entries": unresolved,
            "entries": measurements,
        },
        "comments": {"status": "separate", "source": "figma-comments or Figma UI"},
        "marked_assets": sorted(markers),
    }, nodes, markers


def _render_status(out, target, fmt, expected=None):
    path = out / target
    if not path.is_file():
        return None
    data = path.read_bytes()
    _verify_asset_format(data, fmt, target)
    result = {"status": "downloaded", "path": target, "sha256": hashlib.sha256(data).hexdigest()}
    if fmt in {"PNG", "JPG"}:
        with Image.open(path) as image:
            width, height = image.size
        result["size"] = [width, height]
        if expected and any(abs(got - want) > 2 for got, want in zip((width, height), expected)):
            result.update(status="needs_native_export",
                          reason="实际渲染尺寸与请求比例不符，需核对 Figma 导出和渲染边界。")
    return result


@contextmanager
def _snapshot_lock(out):
    out.mkdir(parents=True, exist_ok=True)
    lock = out / ".fetch.lock"
    try:
        handle = lock.open("x", encoding="utf-8")
    except FileExistsError:
        raise ValueError(f"{out} 的快照正在写入。请等待当前读取结束，或换一个输出目录。") from None
    try:
        with handle:
            handle.write(f"{os.getpid()}\n")
        yield
    finally:
        lock.unlink(missing_ok=True)


def fetch_design(client, file_key, page_id, frames, out, *, version=None, offline=False,
                 asset_ids=(), asset_indices=None):
    page_id = node_id(page_id)
    frames = [node_id(frame) for frame in frames]
    asset_indices = {node_id(asset): index for asset, index in (asset_indices or {}).items()}
    asset_ids = [node_id(asset) for asset in [*asset_ids, *asset_indices]]
    file_key, version = parse_file(file_key, version)
    out = Path(out)
    if offline:
        return _fetch_design(client, file_key, page_id, frames, out, version, True, asset_ids, asset_indices or {})
    with _snapshot_lock(out):
        return _fetch_design(client, file_key, page_id, frames, out, version, False, asset_ids, asset_indices or {})


def _fetch_design(client, file_key, page_id, frames, out, version, offline, asset_ids, asset_indices):
    frames = sorted(set(frames))
    if not frames:
        raise ValueError("至少指定一个 --frame-id。")
    manifest_path = out / "manifest.json"
    canvas_path = out / "figma-page.json"
    cached = {}
    if manifest_path.is_file():
        saved = json.loads(manifest_path.read_text(encoding="utf-8"))
        if (saved.get("schema_version") != 1 or saved.get("source") != "figma-rest"
                or saved.get("file_key") != file_key or saved.get("page_id") != page_id
                or (version is not None and version != saved.get("version"))):
            raise ValueError("现有快照的文件、页面或版本不匹配，请使用另一个 --out 目录。")
        version = _version(saved, version)
        captured_at = saved["captured_at"]
        raw_canvas = canvas_path.read_bytes()
        if hashlib.sha256(raw_canvas).hexdigest() != saved.get("snapshot_sha256"):
            raise ValueError("本地图层快照已变化，请用另一个目录重新读取 Figma。")
        canvas = json.loads(raw_canvas)
        cached = {r["path"]: r for r in saved["renders"]}
    else:
        if offline:
            raise ValueError("离线模式找不到既有 Figma 快照。")
        if any(path.name != ".fetch.lock" for path in out.iterdir()):
            raise ValueError("--out 必须是空目录或既有 Figma 快照目录。")
        canvas, version = _read_page(client, file_key, page_id, version)
        raw_canvas = (json.dumps(canvas, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        captured_at = datetime.now(timezone.utc).isoformat()
    if not isinstance(canvas, dict) or canvas.get("id") != page_id or canvas.get("type") != "CANVAS":
        raise ValueError("--page-id 必须是包含目标画板的 Figma 页面节点（CANVAS）。")

    scopes = []
    assets = {}
    pending = defaultdict(list)
    for frame in frames:
        scope, nodes, markers = _describe_scope(canvas, frame)
        scopes.append(scope)
        node = nodes[frame]
        expected = tuple(node["absoluteBoundingBox"][edge] * 2 for edge in ("width", "height"))
        target = f"references/{frame.replace(':', '-').replace(';', '_')}@2x.png"
        scope["reference"] = {"source": "REST render", "scale": 2}
        pending[("PNG", 2, True, True)].append((frame, target, expected, scope["reference"]))
        for nid, (formats, _) in sorted(markers.items()):
            if nid in assets:
                continue
            index, fmt, scale = _asset_preset(nodes[nid], formats, asset_indices.get(nid))
            asset = assets[nid] = {
                "node_id": nid, "format": fmt, "export_index": index,
                "export_settings": nodes[nid].get("exportSettings", []), "slice": nodes[nid]["type"] == "SLICE",
                "status": "not_requested",
            }
            if scale is None:
                asset.update(status="needs_native_export", reason="REST 未能按原设置直接请求此导出。")
                continue
            safe_id = nid.replace(":", "-").replace(";", "_")
            target = f"assets/{safe_id}-{index}.{FORMAT_EXT[fmt]}"
            # Slice uses the page content inside its bounds. An asset returned by
            # REST remains a candidate until its original export range is verified.
            asset.update(source="REST export candidate", scale=scale)
            pending[(fmt, scale, asset["slice"], not asset["slice"])].append((nid, target, None, asset))
    if unknown := set(asset_ids) - assets.keys():
        raise ValueError(f"请求的素材不在目标画板的 Export/Slice 清单内：{', '.join(sorted(unknown))}")
    manifest = {
        "schema_version": 1, "source": "figma-rest", "file_key": file_key, "version": version,
        "review_status": "not_reviewed",
        "page_id": page_id, "captured_at": captured_at, "snapshot": canvas_path.name,
        "snapshot_sha256": hashlib.sha256(raw_canvas).hexdigest(),
        "scopes": scopes, "assets": list(assets.values()), "renders": list(cached.values()),
    }
    if not manifest_path.is_file():
        _write(canvas_path, raw_canvas)
        _save_json(manifest_path, manifest)
    try:
        for (fmt, scale, absolute, contents_only), entries in pending.items():
            missing = []
            for nid, target, expected, record in entries:
                is_reference = expected is not None
                previous = cached.get(target)
                path = out / target
                if previous and path.is_file() and previous["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest():
                    record.update(previous)
                elif is_reference or nid in asset_ids:
                    record["status"] = "missing" if offline else "pending"
                    missing.append((nid, target, expected, record))
            if offline:
                continue
            for start in range(0, len(missing), BATCH_SIZE):
                rows = missing[start:start + BATCH_SIZE]
                payload = client.get(
                    f"images/{file_key}", ids=",".join(dict.fromkeys(r[0] for r in rows)), version=version,
                    format=fmt.lower(), scale=scale, use_absolute_bounds=str(absolute).lower(),
                    contents_only=str(contents_only).lower(),
                )
                urls = payload.get("images")
                if not isinstance(urls, dict):
                    raise ValueError("Figma REST 返回了无效的图片列表。")
                downloaded = {}
                for nid, target, expected, record in rows:
                    url = urls.get(nid)
                    if not isinstance(url, str) or not url:
                        record.update(status="needs_native_export", reason="REST 未返回该节点的渲染图。")
                        continue
                    if nid not in downloaded:
                        data = client.download(url)
                        _verify_asset_format(data, fmt, nid)
                        downloaded[nid] = data
                    _write(out / target, downloaded[nid])
                    cached[target] = _render_status(out, target, fmt, expected)
                    record.update(cached[target])
    finally:
        if not offline:
            manifest["renders"] = list(cached.values())
            _save_json(manifest_path, manifest)
    ready = all(s["reference"].get("status") == "downloaded" for s in scopes)
    ready = ready and all(assets[nid]["status"] == "downloaded" for nid in asset_ids)
    return manifest, ready


def build_parser():
    import argparse

    parser = argparse.ArgumentParser(
        description="通过 Figma REST API 获取可复用设计快照与导出图，不调用 MCP 或写入 Figma。"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    pages = commands.add_parser("pages", help="读取文件中的页面 ID 与名称")
    pages.add_argument("--file", required=True, help="Figma 文件 key 或 HTTPS 设计链接")
    pages.add_argument("--version", help="可选的固定 Figma 版本 ID")
    pages.add_argument("--keychain-service", help="可选的 macOS 钥匙串 service 名称")
    pages.add_argument("--keychain-account", help="钥匙串中令牌对应的账号")

    fetch = commands.add_parser("fetch", help="获取页面快照、画板参考图和选定的标记素材")
    fetch.add_argument("--file", required=True, help="Figma 文件 key 或 HTTPS 设计链接")
    fetch.add_argument("--page-id", required=True, help="包含目标画板的页面节点 ID")
    fetch.add_argument("--frame-id", required=True, action="append", help="目标画板 ID，可重复指定")
    fetch.add_argument("--asset-id", action="append", default=[], help="要从 REST 导出的标记节点 ID，可重复指定")
    fetch.add_argument("--asset-setting", action="append", default=[], metavar="NODE_ID=INDEX",
                       help="为某标记节点选择指定的 exportSettings 序号，可重复指定")
    fetch.add_argument("--version", help="可选的固定 Figma 版本 ID")
    fetch.add_argument("--out", required=True, type=Path, help="本地快照目录，可复用既有目录")
    fetch.add_argument("--offline", action="store_true", help="仅验证已有快照和缓存，不请求 Figma")
    fetch.add_argument("--keychain-service", help="可选的 macOS 钥匙串 service 名称")
    fetch.add_argument("--keychain-account", help="钥匙串中令牌对应的账号")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        if args.keychain_account and not args.keychain_service:
            raise ValueError("--keychain-account 需与 --keychain-service 一起使用。")
        file_key, version = parse_file(args.file, args.version)
        client = None if getattr(args, "offline", False) else FigmaREST(args.keychain_service, args.keychain_account)
        if args.command == "pages":
            if client is None:
                raise ValueError("pages 命令需要在线连接 Figma REST API。")
            print(json.dumps(list_pages(client, file_key, version), ensure_ascii=False, indent=2))
            return 0
        asset_indices = {}
        for item in args.asset_setting:
            if "=" not in item:
                raise ValueError("--asset-setting 格式须为 NODE_ID=INDEX。")
            raw_id, raw_index = item.split("=", 1)
            nid = node_id(raw_id)
            try:
                index = int(raw_index)
            except ValueError:
                raise ValueError("--asset-setting 的 INDEX 必须是非负整数。") from None
            if index < 0 or nid in asset_indices:
                raise ValueError("--asset-setting 序号须为非负整数，且每个节点只指定一次。")
            asset_indices[nid] = index
        manifest, ready = fetch_design(
            client, file_key, args.page_id, args.frame_id, args.out,
            version=version, offline=args.offline,
            asset_ids=[*args.asset_id, *asset_indices], asset_indices=asset_indices,
        )
        print(json.dumps({
            "manifest": str(args.out / "manifest.json"),
            "version": manifest["version"],
            "ready": ready,
            "ready_scope": "requested_downloads_only",
            "review_status": "not_reviewed",
            "references": [scope["reference"] for scope in manifest["scopes"]],
            "assets": manifest["assets"],
        }, ensure_ascii=False, indent=2))
        return 0 if ready else 2
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
        print(f"错误：{error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
