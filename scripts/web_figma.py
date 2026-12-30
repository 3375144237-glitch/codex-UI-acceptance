"""Use one versioned Figma REST baseline for web comparison and export."""

import json
import math
import shutil
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

if __package__:
    from . import figma_source as figma
    from .asset_review import index_canvas
else:
    import figma_source as figma
    from asset_review import index_canvas


LOCAL = Path("inputs/figma")
MANIFEST = "manifest.json"
PAGE = "figma-page.json"


def _read_manifest(folder):
    path = folder / MANIFEST
    if not path.is_file():
        raise ValueError(f"找不到 Figma REST 基准清单：{path}")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or manifest.get("source") != "figma-rest":
        raise ValueError("需要由 Figma REST 读取的基准清单。")
    return manifest


def _find_page(client, key, frame, version):
    def search(tree, page=None):
        if tree.get("type") == "CANVAS":
            page = tree["id"]
        if tree.get("id") == frame:
            return page
        for child in tree.get("children", []):
            if found := search(child, page):
                return found
        return None

    # Most frames are direct children of the page. A nested frame can need a
    # deeper response, pinned to the version found by the first request.
    for depth in (2, 3, None):
        try:
            response = client.get(f"files/{key}", ids=frame, depth=depth, version=version)
        except figma.IncompleteResponse:
            break
        version = figma._version(response, version)
        if page := search(response.get("document") or {}):
            if page != frame:
                return page, version
    raise ValueError(f"REST 无法定位画板 {frame} 所在页面。请核对链接，或指定 --figma-page-id。")


def link_target(args):
    key, version = figma.parse_file(args.figma, args.figma_version)
    selected = parse_qs(urlsplit(args.figma).query).get("node-id", [None])[0]
    if selected and args.figma_frame_id and figma.node_id(selected) != figma.node_id(args.figma_frame_id):
        raise ValueError("链接中的画板 ID 与 --figma-frame-id 不一致。")
    frame = selected or args.figma_frame_id
    return key, version, figma.node_id(frame) if frame else None


def obtain(args, temp):
    if args.keychain_account and not args.keychain_service:
        raise ValueError("--keychain-account 需与 --keychain-service 一起使用。")
    if args.figma_snapshot:
        if args.keychain_service or args.keychain_account or args.figma_page_id:
            raise ValueError("--figma-snapshot 使用清单所记页面，离线核验无需钥匙串。")
        folder = args.figma_snapshot.resolve()
        saved = _read_manifest(folder)
        key, version, linked_frame = link_target(args) if args.figma else (None, args.figma_version, None)
        if (key and key != saved["file_key"]) or (version and version != saved["version"]):
            raise ValueError("现有快照的文件、页面或版本不匹配，请使用对应版本的快照。")
        frames = [scope["frame_id"] for scope in saved["scopes"]]
        frame = linked_frame or args.figma_frame_id or (frames[0] if len(frames) == 1 else None)
        if not frame:
            raise ValueError("该快照有多个画板，请指定 --figma-frame-id。")
        frame = figma.node_id(frame)
        if frame not in frames:
            raise ValueError("指定画板不在保存的快照范围内。")
        manifest, ready = figma.fetch_design(
            None, saved["file_key"], saved["page_id"], [frame], folder,
            version=version or saved["version"], offline=True,
        )
        acquisition = "cache"
    else:
        key, version, frame = link_target(args)
        if not frame:
            raise ValueError("请使用带 node-id 的 Figma 画板链接，或指定 --figma-frame-id。")
        client = figma.FigmaREST(args.keychain_service, args.keychain_account)
        page = args.figma_page_id
        if not page:
            page, version = _find_page(client, key, frame, version)
        folder = temp / "figma-rest"
        manifest, ready = figma.fetch_design(client, key, page, [frame], folder, version=version)
        acquisition = "rest"
    scope = manifest["scopes"][0]
    reference = scope["reference"]
    if not ready:
        reason = reference.get("reason", "快照中的目标画板参考图缺失或校验失败。")
        raise ValueError(f"Figma 版本 {manifest['version']} 的画板 {frame} 无法建立基准。{reason}")
    return Baseline(folder, manifest, acquisition)


class Baseline:
    def __init__(self, folder, manifest, acquisition):
        self.folder = folder
        self.manifest = manifest
        self.acquisition = acquisition
        self.scope = manifest["scopes"][0]
        self.frame = self.scope["frame_id"]
        self.reference = self.scope["reference"]
        self.path = folder / self.reference["path"]
        self.local_reference = str(LOCAL / self.reference["path"])

    def save(self, session, scope_name):
        target = session / LOCAL
        location = session / self.local_reference
        location.parent.mkdir(parents=True)
        shutil.copy2(self.path, location)
        shutil.copy2(self.folder / PAGE, target / PAGE)
        # Keep the selected frame portable. Other cached renders are not copied.
        assets = [
            {key: value for key, value in asset.items() if key not in {"path", "sha256", "size"}}
            for asset in self.manifest["assets"]
        ]
        for asset in assets:
            if asset["status"] == "downloaded":
                asset["status"] = "not_requested"
        renders = [row for row in self.manifest["renders"] if row["path"] == self.reference["path"]]
        figma._save_json(target / MANIFEST, {**self.manifest, "assets": assets, "renders": renders})
        record = {
            "source": "figma-rest", "acquisition": self.acquisition,
            "manifest": str(LOCAL / MANIFEST), "snapshot": str(LOCAL / PAGE),
            **{key: self.manifest[key] for key in ("file_key", "page_id", "version", "snapshot_sha256")},
            "frame_id": self.frame, "reference": self.local_reference,
            "reference_sha256": self.reference["sha256"],
        }
        asset_scope = {
            "scope": scope_name, "source_status": "scanned", "snapshot": record["snapshot"],
            "frame_id": self.frame, "checks": [
                {"node_id": node, "result": "unverified", "reason": "待核对原导出与实际使用。"}
                for node in self.scope["marked_assets"]
            ],
        }
        return record, asset_scope


def validate_export(review, base):
    record = review.get("design_baseline")
    if record is None and not (base / LOCAL).exists():
        return
    if not isinstance(record, dict) or record.get("source") != "figma-rest":
        raise ValueError("本轮使用 Figma REST，导出需要保留 design_baseline 及其快照。")
    folder = base / LOCAL
    saved = _read_manifest(folder)
    for key in ("file_key", "page_id", "version", "snapshot_sha256"):
        if record.get(key) != saved.get(key):
            raise ValueError("Figma REST 验收基准的文件、页面、版本或哈希已变化。")
    frames = [scope["frame_id"] for scope in saved["scopes"]]
    if frames != [record.get("frame_id")]:
        raise ValueError("Figma REST 验收基准的目标画板已变化。")
    manifest, ready = figma.fetch_design(
        None, saved["file_key"], saved["page_id"], frames, folder, version=saved["version"], offline=True,
    )
    expected = manifest["scopes"][0]["reference"]
    reference = str(LOCAL / expected.get("path", ""))
    snapshot = str(LOCAL / PAGE)
    design = review.get("design") or {}
    if (not ready or record.get("reference_sha256") != expected.get("sha256") or
            record.get("reference") != reference or design.get("original") != reference or
            record.get("snapshot") != snapshot or record.get("manifest") != str(LOCAL / MANIFEST)):
        raise ValueError("Figma REST 参考图或快照引用已变化，不能作为同一版本验收。")
    scopes = (review.get("asset_review") or {}).get("scopes") or []
    if not any(scope.get("source_status") == "scanned" and scope.get("frame_id") == frames[0]
               and isinstance(scope.get("snapshot"), str)
               and (base / scope["snapshot"]).resolve() == (base / snapshot).resolve()
               for scope in scopes if isinstance(scope, dict)):
        raise ValueError("切图与覆盖检查须保留本轮 Figma REST 图层树和目标画板。")


def measurement_source(baseline, mode, target_width):
    canvas = json.loads((baseline.folder / PAGE).read_text(encoding="utf-8"))
    nodes, ancestry, visible = index_canvas(canvas, baseline.frame)
    origin = nodes[baseline.frame]["absoluteBoundingBox"]
    scale = baseline.reference["scale"]

    def resolve(row, keys):
        ids = [figma.node_id(row[key]) for key in keys]
        if len(set(ids)) != len(ids):
            raise ValueError("间距需要两个不同的 Figma 节点。")
        if mode == "px" and target_width != baseline.reference["size"][0]:
            raise ValueError("PX 目标宽度与设计参考图不同，须先核实该视口的 Figma 约束。")
        boxes = []
        for node in ids:
            if not visible.get(node) or (node != baseline.frame and baseline.frame not in ancestry[node]):
                raise ValueError(f"Figma 节点 {node} 不在目标画板的可见范围内。")
            bounds = nodes[node].get("absoluteBoundingBox") or {}
            try:
                x, y, w, h = (bounds.get(key) for key in ("x", "y", "width", "height"))
                if not all(type(v) in (int, float) and math.isfinite(v) for v in (x, y, w, h)) or min(w, h) <= 0:
                    raise ValueError
            except (TypeError, ValueError):
                raise ValueError(f"Figma 节点 {node} 缺少可用布局边界。") from None
            boxes.append((x, y, x + w, y + h))
        first = boxes[0]
        method = row["measure"]
        axis = 0 if method in {"width", "gap-x"} else 1
        if len(boxes) == 2:
            expected = (boxes[1][axis] - first[axis + 2]) * scale
        else:
            expected = (first[axis + 2] - first[axis]) * scale
        left = math.floor((min(box[0] for box in boxes) - origin["x"]) * scale)
        top = math.floor((min(box[1] for box in boxes) - origin["y"]) * scale)
        right = math.ceil((max(box[2] for box in boxes) - origin["x"]) * scale)
        bottom = math.ceil((max(box[3] for box in boxes) - origin["y"]) * scale)
        width, height = baseline.reference["size"]
        if not (0 <= left < right <= width and 0 <= top < bottom <= height):
            raise ValueError("Figma 节点布局框未完整落入本轮画板参考图。")
        return {
            **{name: f'[data-node-id="{node}"]' for name, node in zip(("selector", "to"), ids)},
            **row,
            "expected": expected, "design_bbox": [left, top, right - left, bottom - top],
            "design_basis": f"Figma REST 版本 {baseline.manifest['version']}，节点 {'、'.join(ids)} 的布局边界。",
        }

    return resolve
