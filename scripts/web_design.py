"""Select and record the design evidence for a browser review."""

import json
import shutil
from pathlib import Path

if __package__:
    from . import web_figma
    from .asset_review import find_asset_markers
else:
    import web_figma
    from asset_review import find_asset_markers


TRACE = Path("inputs/design-source.json")
ALT_TREE = Path("inputs/design-tree.json")
ALTERNATIVES = {"mcp", "figma-ui", "native-export"}
LABELS = {"rest": "在线 REST", "cache": "REST 快照", "mcp": "MCP",
          "figma-ui": "Figma 界面", "native-export": "Figma 原生导出", "local-image": "本地设计图"}


def can_resume(session):
    """Only a run waiting for design evidence can reuse its output directory."""
    trace = session / TRACE
    if set(session.iterdir()) != {trace.parent} or not trace.is_file():
        return False
    data = json.loads(trace.read_text(encoding="utf-8"))
    return (set(trace.parent.iterdir()) == {trace}
            and isinstance(data, dict) and data.get("status") == "needs-design")


def _record(session, trace):
    web_figma.figma._save_json(session / TRACE, trace)


def _linked_target(args):
    if not args.figma:
        return {}
    key, version, frame = web_figma.link_target(args)
    return {"file_key": key, "version": version, "frame_id": frame}


def _outside_session(path, session, label):
    if session.resolve() in path.resolve().parents:
        raise ValueError(f"{label}须使用现有原始文件，不能来自本轮新建的输出目录。")
    return path.resolve()


def _alternative(args, session, target):
    if not args.design_evidence:
        if not args.design:
            return None
        return _outside_session(Path(args.design), session, "本地设计图"), {"source": "local-image"}, None

    evidence = _outside_session(args.design_evidence, session, "设计证据清单")
    data = json.loads(evidence.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("source") not in ALTERNATIVES:
        raise ValueError("设计证据清单的 source 须为 mcp、figma-ui 或 native-export。")
    details = {"source": data["source"]}
    for field in ("file_key", "version", "frame_id", "reference", "snapshot"):
        if field in data and (not isinstance(data[field], str) or not data[field].strip()):
            raise ValueError(f"设计证据清单的 {field} 须为非空文本。")
    if "frame_id" in data:
        data["frame_id"] = web_figma.figma.node_id(data["frame_id"])
    for field in ("file_key", "version", "frame_id"):
        if target.get(field) and data.get(field) and target[field] != data[field]:
            raise ValueError(f"设计证据的 {field} 与指定的 Figma 目标不一致。")
        if field in data:
            details[field] = data[field]
    reference = (evidence.parent / data["reference"]).resolve() if data.get("reference") else None
    if args.design and reference and Path(args.design).resolve() != reference:
        raise ValueError("设计证据中的 reference 与 --design 指定的原图不一致。")
    if not (reference or args.design):
        raise ValueError("设计证据清单须提供 reference 原图，或同时传入 --design。")
    image = _outside_session(reference or Path(args.design), session, "设计参考图")
    snapshot = None
    if data.get("snapshot"):
        if not details.get("frame_id"):
            raise ValueError("提供设计图层树时，证据清单须注明对应的 frame_id。")
        snapshot = _outside_session(evidence.parent / data["snapshot"], session, "设计图层树")
        tree = json.loads(snapshot.read_text(encoding="utf-8"))
        # Reject truncated or unrelated trees that cannot support marker inventory.
        find_asset_markers(tree, details["frame_id"])
    return image, details, snapshot


def select(args, temp, session):
    target = _linked_target(args)
    trace = {"scope": args.scope, "target": target, "attempts": []}
    attempts = trace["attempts"]
    if not (args.figma or args.figma_snapshot or args.design or args.design_evidence):
        raise ValueError("请提供 --figma、--figma-snapshot、--design 或 --design-evidence。")
    if not (args.figma or args.figma_snapshot) and any((
        args.figma_frame_id, args.figma_page_id, args.figma_version, args.keychain_service, args.keychain_account
    )):
        raise ValueError("Figma 参数须配合 --figma 或 --figma-snapshot 使用。")

    if args.figma_snapshot or (args.figma and args.scope == "page"):
        method = "cache" if args.figma_snapshot else "rest"
        try:
            baseline = web_figma.obtain(args, temp)
        except (ValueError, OSError) as error:
            attempts.append({"source": method, "status": "failed", "reason": str(error)})
            _record(session, {**trace, "status": "needs-design"})
            if args.figma_snapshot or not (args.design or args.design_evidence):
                suffix = ("请核对同版快照，或为另一个设计版本开启新批次。" if args.figma_snapshot
                          else "可用 Codex 的 Figma MCP 或界面补齐证据，再带 --design-evidence 或 --design 重试。")
                raise ValueError(f"{LABELS[method]}读取失败。{error} {suffix}") from error
        else:
            attempts.append({"source": method, "status": "ready"})
            return baseline.path, baseline, trace, None, None

    if args.figma and args.scope == "component":
        trace["preferred"] = "mcp"
    try:
        alternate = _alternative(args, session, target)
    except (ValueError, OSError):
        _record(session, {**trace, "status": "needs-design"})
        raise
    if alternate is None:
        _record(session, {**trace, "status": "needs-design"})
        raise ValueError("局部设计优先由 Codex 使用 Figma MCP 核对目标节点。取得原图后，"
                         "带 --design-evidence 或 --design 重试同一目录。")
    image, evidence, snapshot = alternate
    attempts.append({"source": evidence["source"], "status": "provided"})
    return image, None, trace, evidence, snapshot


def save(session, trace, scope_name, design_ref, baseline, alternative, snapshot):
    """Persist the selected source before capturing the development page."""
    if baseline:
        record, scope = baseline.save(session, scope_name)
        actual = {"source": baseline.acquisition, **{
            key: record[key] for key in ("file_key", "version", "frame_id", "reference", "snapshot")
        }}
    else:
        record = None
        actual = {**alternative, "reference": design_ref}
        if snapshot:
            tree = json.loads(snapshot.read_text(encoding="utf-8"))
            frame = actual["frame_id"]
            checks = [{"node_id": node, "result": "unverified", "reason": "待核对原导出与实际使用。"}
                      for node in find_asset_markers(tree, frame)]
            shutil.copy2(snapshot, session / ALT_TREE)
            actual["snapshot"] = str(ALT_TREE)
            scope = {"scope": scope_name, "source_status": "scanned", "snapshot": str(ALT_TREE),
                     "frame_id": frame, "checks": checks}
        else:
            scope = {"scope": scope_name, "source_status": "unavailable", "checks": [],
                     "reason": "设计证据未包含可核对的图层树，图层和切图覆盖仍待确认。"}
    _record(session, {**trace, "status": "ready", "used": actual})
    return record, scope
