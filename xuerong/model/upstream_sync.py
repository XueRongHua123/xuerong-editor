# -*- coding: utf-8 -*-
"""9-2 上游更新检测引擎与三方合并后端（父 mod 更新跟随）。

基于 `xuerong.core.adopt_base`（`.xuerong/adopt_base/`）记录的 COW 接管基线，
扫描顶层可写 submod 与下层父 mod / 原版的差异，判定六类状态并执行安全合并：
  - conflict       : 双向修改同一区段，或双向改动的二进制/无快照文件
  - auto_mergeable : 双向修改无冲突区段，可无损三方合并
  - parent_only    : 接管后用户未改，父层已更新，可一键快进
  - parent_removed : 原有基线记录，但当前父层已删去该文件
  - no_base        : 历史手工覆写无基线记录且与当前父层不一致
  - clean          : 上游未变或当前内容已与父层一致

硬约束：
  - 纯 Python 实现三方合并，不依赖外部 git / diff3 命令；
  - 文本合并与写盘必须先 backup + snapshot，保留历史；
  - `.txt` / `.gui` / `.gfx` 写前校验括号配平；
  - 仅 `.yml` 写 UTF-8 BOM，其余文本一律无 BOM；
  - 全部文件操作使用 `with` 上下文管理器。
"""
import difflib
import io
import os
import re

from xuerong import state
from xuerong.core import adopt_base, paths
from xuerong.core.text import (
    _atomic_write,
    braces_balanced,
    find_blocks,
    strip_comments,
    top_items,
)
from xuerong.model import history

_SKIP_DIRS = {
    "__pycache__", ".git", ".svn", ".hg", ".vscode", ".idea",
    ".xuerong", ".xr_backups", "backup", "backups", "output", "history",
    "cache", "focus_editor_exports", "map_cache", "tmp",
}
_SKIP_FILES = {"thumbs.db", ".ds_store", "desktop.ini"}
_SKIP_EXTS = (".bak", ".tmp", ".orig", ".pyc", ".pyo", ".log", ".swp", ".autosave")
_BRACE_CHECK_EXTS = (".txt", ".gui", ".gfx")
_MAX_DIFF_LINES = 400
_MAX_OBJ_IDS = 80

_STATUS_RANK = {
    "conflict": 0,
    "auto_mergeable": 1,
    "parent_only": 2,
    "parent_removed": 3,
    "no_base": 4,
    "clean": 5,
}

_STATUS_LABEL = {
    "conflict": "存在冲突",
    "auto_mergeable": "可自动合并",
    "parent_only": "仅父层更新",
    "parent_removed": "父层已删除",
    "no_base": "无基线记录",
    "clean": "无需处理",
}


def _safe_rel(rel):
    """校验并返回规范化的相对路径（拒绝越界、绝对路径及 .xuerong 元数据路径）。"""
    raw = (rel or "").strip()
    if not raw:
        return None, "缺少文件路径"
    if raw.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", raw):
        return None, "路径不能为绝对路径"
    parts = [p for p in raw.replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None, "非法相对路径"
    rel_n = adopt_base.norm_rel("/".join(parts))
    if not rel_n or rel_n.startswith(adopt_base.META_DIR_NAME + "/"):
        return None, "禁止访问元数据目录"
    if rel_n.lower() == "descriptor.mod":
        return None, "descriptor.mod 不参与上游合并"
    return rel_n, ""


def _rel_join(base_dir, rel_n):
    return os.path.join(base_dir, *rel_n.split("/"))


def _resolve_top_and_parents(root=None):
    """解析当前顶层可写 submod 及位于其下方的全部父层（由底到顶）。"""
    top = None
    picked = paths._pick(root)
    cands = []
    if picked:
        cands.append(picked)
    for r in reversed(state.roots() or []):
        if r and r not in cands:
            cands.append(r)

    for cand in cands:
        if cand and os.path.isdir(cand) and not paths.is_readonly_mod(cand):
            top = os.path.abspath(cand)
            break
        for lay in reversed(paths.mod_layers(cand) or []):
            if lay and os.path.isdir(lay) and not paths.is_readonly_mod(lay):
                top = os.path.abspath(lay)
                break
        if top:
            break

    if not top:
        return None, [], "找不到可写的 submod 目录（当前加载层均为只读）"

    ab_top_norm = os.path.normcase(top)
    chain = paths.mod_layers(top) or [top]
    parent_layers = []
    for lay in chain:
        if not lay:
            continue
        ab_lay = os.path.abspath(lay)
        if os.path.normcase(ab_lay) == ab_top_norm:
            continue
        if os.path.isdir(ab_lay):
            parent_layers.append(ab_lay)
    return top, parent_layers, ""


def _find_parent_file(rel_n, parent_layers):
    """沿父层由顶到底查找首个同名文件，返回 (abs_path, layer_root)。"""
    for lay in reversed(parent_layers or []):
        cand = _rel_join(lay, rel_n)
        if os.path.isfile(cand):
            return cand, lay
    return None, None


def _decode_bytes(raw):
    """按 UTF-8（自动容错 BOM）解码文本字节，并检测是否为有效文本。"""
    if raw is None:
        return ""
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    return raw.decode("utf-8", errors="replace")


def _read_bytes(path):
    with io.open(path, "rb") as fh:
        return fh.read()


def _is_text_file(rel_n, raw=None):
    if adopt_base._is_text_rel(rel_n):
        return True
    if raw is not None and b"\x00" not in raw[:8192]:
        ext = os.path.splitext(rel_n.lower())[1]
        if ext == "":
            return True
    return False


def _split_norm_lines(text):
    norm = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    return norm.splitlines(), norm.endswith("\n")


def _project_window(base_lines, target_lines, events, ws, we):
    """将窗口 [ws, we] 内的非 equal 事件序列投影为单方目标行列表。"""
    out = []
    cur = ws
    for i1, i2, j1, j2 in events:
        if i1 > cur:
            out.extend(base_lines[cur:i1])
        out.extend(target_lines[j1:j2])
        cur = i2
    if cur < we:
        out.extend(base_lines[cur:we])
    return out


def merge3_text(base_text, mine_text, parent_text):
    """纯 Python 行级三方合并（base-anchored）。

    返回:
      {
        "ok": True,
        "has_conflicts": bool,
        "conflict_count": int,
        "merged_text": str,
        "conflicts": [{"index", "base", "mine", "parent"}],
        "stats": {"mine_hunks", "parent_hunks", "both_same_hunks"},
      }
    """
    eol = "\r\n" if "\r\n" in (mine_text or "") else "\n"
    base_lines, base_nl = _split_norm_lines(base_text)
    mine_lines, mine_nl = _split_norm_lines(mine_text)
    parent_lines, parent_nl = _split_norm_lines(parent_text)

    sm_m = difflib.SequenceMatcher(None, base_lines, mine_lines, autojunk=False)
    sm_p = difflib.SequenceMatcher(None, base_lines, parent_lines, autojunk=False)

    raw_events = []
    for tag, i1, i2, j1, j2 in sm_m.get_opcodes():
        if tag != "equal":
            raw_events.append((i1, i2, "mine", j1, j2))
    for tag, i1, i2, j1, j2 in sm_p.get_opcodes():
        if tag != "equal":
            raw_events.append((i1, i2, "parent", j1, j2))

    # 纯插入 (i1 == i2) 排在同一起点的替换/删除之前，避免在既有修改边界相邻处误报冲突
    raw_events.sort(key=lambda ev: (ev[0], 0 if ev[0] == ev[1] else 1, ev[1]))

    windows = []
    for i1, i2, side, j1, j2 in raw_events:
        if not windows:
            w = {"ws": i1, "we": i2, "mine": [], "parent": []}
            w[side].append((i1, i2, j1, j2))
            windows.append(w)
            continue
        prev = windows[-1]
        p_ws, p_we = prev["ws"], prev["we"]
        if p_ws == p_we and i1 == i2:
            overlap = (i1 == p_ws)
        elif p_ws == p_we:
            overlap = False
        else:
            overlap = (i1 < p_we)
        if overlap:
            prev["we"] = max(p_we, i2)
            prev[side].append((i1, i2, j1, j2))
        else:
            w = {"ws": i1, "we": i2, "mine": [], "parent": []}
            w[side].append((i1, i2, j1, j2))
            windows.append(w)

    out_lines = []
    conflicts = []
    mine_hunks = 0
    parent_hunks = 0
    both_same_hunks = 0
    cursor = 0

    for w in windows:
        ws, we = w["ws"], w["we"]
        if ws > cursor:
            out_lines.extend(base_lines[cursor:ws])
        has_m = bool(w["mine"])
        has_p = bool(w["parent"])
        if has_m and not has_p:
            out_lines.extend(_project_window(base_lines, mine_lines, w["mine"], ws, we))
            mine_hunks += 1
        elif has_p and not has_m:
            out_lines.extend(_project_window(base_lines, parent_lines, w["parent"], ws, we))
            parent_hunks += 1
        else:
            m_seg = _project_window(base_lines, mine_lines, w["mine"], ws, we)
            p_seg = _project_window(base_lines, parent_lines, w["parent"], ws, we)
            if m_seg == p_seg:
                out_lines.extend(m_seg)
                both_same_hunks += 1
            else:
                b_seg = base_lines[ws:we]
                idx = len(conflicts) + 1
                conflicts.append({
                    "index": idx,
                    "base": eol.join(b_seg),
                    "mine": eol.join(m_seg),
                    "parent": eol.join(p_seg),
                })
                out_lines.append("<<<<<<< MINE (当前 Submod)")
                out_lines.extend(m_seg)
                out_lines.append("||||||| BASE (接管基线)")
                out_lines.extend(b_seg)
                out_lines.append("=======")
                out_lines.extend(p_seg)
                out_lines.append(">>>>>>> PARENT (父层最新)")
        cursor = we

    if cursor < len(base_lines):
        out_lines.extend(base_lines[cursor:])

    merged_text = eol.join(out_lines)
    if merged_text and (mine_nl or parent_nl or base_nl):
        merged_text += eol

    return {
        "ok": True,
        "has_conflicts": bool(conflicts),
        "conflict_count": len(conflicts),
        "merged_text": merged_text,
        "conflicts": conflicts,
        "stats": {
            "mine_hunks": mine_hunks,
            "parent_hunks": parent_hunks,
            "both_same_hunks": both_same_hunks,
        },
    }


def _norm_block(txt):
    return re.sub(r"\s+", " ", (txt or "").strip())


def _extract_focus_map(text):
    clean = strip_comments(text or "")
    objs = {}
    for _, _, body in find_blocks(clean, "shared_focus"):
        m = re.search(r'(?m)^\s*id\s*=\s*"?([A-Za-z0-9_.\-]+)"?', body)
        if m:
            objs[m.group(1)] = _norm_block(body)
    for _, _, body in find_blocks(clean, "focus_tree"):
        for k, v, is_blk in top_items(body):
            if not is_blk or k != "focus":
                continue
            m = re.search(r'(?m)^\s*id\s*=\s*"?([A-Za-z0-9_.\-]+)"?', v)
            if m:
                objs[m.group(1)] = _norm_block(v)
    return objs


def _extract_event_map(text):
    clean = strip_comments(text or "")
    objs = {}
    for k, v, is_blk in top_items(clean):
        if not is_blk or not k.endswith("_event"):
            continue
        m = re.search(r'(?m)^\s*id\s*=\s*"?([A-Za-z0-9_.\-]+)"?', v)
        if m:
            objs[m.group(1)] = _norm_block(v)
    return objs


def _extract_idea_map(text):
    clean = strip_comments(text or "")
    objs = {}
    for _, _, body in find_blocks(clean, "ideas"):
        for k, v, is_blk in top_items(body):
            if not is_blk:
                continue
            # ideas 下直接是精神或槽位块（country / industrial_concern 等）
            sub_items = [x for x in top_items(v) if x[2]]
            if sub_items and not re.search(r'(?m)^\s*(modifier|allowed|picture|removal_cost)\s*=', v):
                for k2, v2, is_blk2 in sub_items:
                    if is_blk2:
                        objs[k2] = _norm_block(v2)
            else:
                objs[k] = _norm_block(v)
    return objs


def _extract_object_summary(rel_n, base_text, parent_text):
    """对国策 / 事件 / 国家精神文件提取父层新增、删除、修改的对象 ID 摘要。"""
    low = rel_n.lower()
    if low.startswith("common/national_focus/") and low.endswith(".txt"):
        cat, fn = "focus", _extract_focus_map
    elif low.startswith("events/") and low.endswith(".txt"):
        cat, fn = "event", _extract_event_map
    elif low.startswith("common/ideas/") and low.endswith(".txt"):
        cat, fn = "idea", _extract_idea_map
    else:
        return None

    b_map = fn(base_text)
    p_map = fn(parent_text)
    added = sorted(k for k in p_map if k not in b_map)
    removed = sorted(k for k in b_map if k not in p_map)
    modified = sorted(k for k in p_map if k in b_map and p_map[k] != b_map[k])
    return {
        "cat": cat,
        "added_count": len(added),
        "removed_count": len(removed),
        "modified_count": len(modified),
        "added": added[:_MAX_OBJ_IDS],
        "removed": removed[:_MAX_OBJ_IDS],
        "modified": modified[:_MAX_OBJ_IDS],
    }


def _unified_diff(text_a, text_b, label_a, label_b):
    la = (text_a or "").replace("\r\n", "\n").splitlines()
    lb = (text_b or "").replace("\r\n", "\n").splitlines()
    lines = list(difflib.unified_diff(la, lb, fromfile=label_a, tofile=label_b, lineterm=""))
    truncated = len(lines) > _MAX_DIFF_LINES
    return "\n".join(lines[:_MAX_DIFF_LINES]), truncated


def _evaluate_entry(top, rel_n, entry, parent_layers):
    """判定单个文件在三层（base / mine / parent）中的同步状态与详情。"""
    mine_path = _rel_join(top, rel_n)
    if not os.path.isfile(mine_path):
        return None

    parent_path, parent_root = _find_parent_file(rel_n, parent_layers)
    mine_sha, mine_size = adopt_base.file_sha256(mine_path)
    mine_raw = None
    if mine_size <= adopt_base.MAX_SNAPSHOT_BYTES:
        mine_raw = _read_bytes(mine_path)

    is_text = _is_text_file(rel_n, mine_raw)
    base_bytes = adopt_base.read_base_bytes(top, rel_n) if entry else None
    has_base = bool(entry)
    base_sha = (entry or {}).get("base_sha256") or ""

    if parent_path is None:
        if not has_base:
            return None
        return {
            "rel": rel_n,
            "status": "parent_removed",
            "status_label": _STATUS_LABEL["parent_removed"],
            "is_text": is_text,
            "is_binary": not is_text,
            "has_base": True,
            "has_snapshot": base_bytes is not None,
            "source_layer": (entry or {}).get("source_layer") or "",
            "source_version": (entry or {}).get("source_version") or "",
            "parent_layer": "",
            "parent_version": "",
            "conflict_count": 0,
            "reason": "父层已删除或移除了该文件",
            "mine_path": mine_path,
            "parent_path": None,
            "parent_root": None,
            "entry": entry,
        }

    parent_sha, parent_size = adopt_base.file_sha256(parent_path)
    p_name, p_ver, _p_game = adopt_base._source_layer_meta(
        parent_root, is_game=paths.is_under_game(parent_root)
    )

    reason = ""
    conflict_count = 0
    merge_res = None

    if not has_base:
        status = "clean" if mine_sha == parent_sha else "no_base"
        if status == "no_base":
            reason = "未记录接管基线，需人工确认是否以父层为新基线"
    else:
        if parent_sha == base_sha or mine_sha == parent_sha:
            status = "clean"
        elif mine_sha == base_sha:
            status = "parent_only"
            reason = "submod 尚未改动该文件，可直接同步父层最新"
        else:
            if not is_text:
                status = "conflict"
                reason = "二进制文件在父层与 submod 中均有改动"
            elif base_bytes is None:
                status = "conflict"
                reason = "文件过大或缺少基线原文快照，无法自动三方合并"
            else:
                parent_raw = _read_bytes(parent_path)
                if mine_raw is None:
                    mine_raw = _read_bytes(mine_path)
                merge_res = merge3_text(
                    _decode_bytes(base_bytes),
                    _decode_bytes(mine_raw),
                    _decode_bytes(parent_raw),
                )
                if merge_res["has_conflicts"]:
                    status = "conflict"
                    conflict_count = merge_res["conflict_count"]
                    reason = "存在 %d 处内容冲突" % conflict_count
                else:
                    status = "auto_mergeable"
                    reason = "双方改动无重叠，可自动三方合并"

    return {
        "rel": rel_n,
        "status": status,
        "status_label": _STATUS_LABEL[status],
        "is_text": is_text,
        "is_binary": not is_text,
        "has_base": has_base,
        "has_snapshot": base_bytes is not None,
        "source_layer": (entry or {}).get("source_layer") or p_name,
        "source_version": (entry or {}).get("source_version") or p_ver,
        "parent_layer": p_name,
        "parent_version": p_ver,
        "mine_size": mine_size,
        "parent_size": parent_size,
        "conflict_count": conflict_count,
        "reason": reason,
        "mine_path": mine_path,
        "parent_path": parent_path,
        "parent_root": parent_root,
        "entry": entry,
        "_merge": merge_res,
    }


def _collect_candidate_rels(top, entries, parent_layers):
    """汇总 manifest 已登记路径 + 本地与父层重合路径（大小写去重）。"""
    seen = {}
    for _k, ent in (entries or {}).items():
        rel_n = adopt_base.norm_rel((ent or {}).get("rel") or "")
        if rel_n and rel_n.lower() not in seen:
            seen[rel_n.lower()] = (rel_n, ent)

    ab_top = os.path.abspath(top)
    for cur, dirs, files in os.walk(ab_top, topdown=True):
        dirs[:] = [
            d for d in sorted(dirs)
            if d.lower() not in _SKIP_DIRS and not d.startswith(".")
        ]
        at_root = (os.path.abspath(cur) == ab_top)
        for fn in sorted(files):
            low = fn.lower()
            if at_root and low.endswith(".mod"):
                continue
            if low in _SKIP_FILES or low.endswith(_SKIP_EXTS) or fn.endswith("~"):
                continue
            full = os.path.join(cur, fn)
            rel_n = adopt_base.norm_rel(os.path.relpath(full, ab_top))
            rk = rel_n.lower()
            if rk in seen:
                continue
            p_path, _p_root = _find_parent_file(rel_n, parent_layers)
            if p_path is not None:
                seen[rk] = (rel_n, None)
    return list(seen.values())


def scan_upstream_sync(root=None, status_filter="all", dir_filter="", query="", limit=200):
    """扫描当前顶层可写 submod 与下层父 mod 的更新同步状态。"""
    top, parent_layers, err = _resolve_top_and_parents(root)
    if err:
        return {"ok": False, "msg": err}

    manifest = adopt_base.load_manifest(top)
    entries = manifest.get("entries") or {}
    cands = _collect_candidate_rels(top, entries, parent_layers)

    stats = {
        "total": 0,
        "actionable": 0,
        "conflict": 0,
        "auto_mergeable": 0,
        "parent_only": 0,
        "parent_removed": 0,
        "no_base": 0,
        "clean": 0,
    }
    sf = (status_filter or "all").strip().lower()
    df = adopt_base.norm_rel(dir_filter).lower()
    q = (query or "").strip().lower()
    try:
        lim = max(1, min(int(limit or 200), 1000))
    except Exception:
        lim = 200

    matched = []
    for rel_n, ent in cands:
        ev = _evaluate_entry(top, rel_n, ent, parent_layers)
        if ev is None:
            continue
        st = ev["status"]
        stats["total"] += 1
        stats[st] = stats.get(st, 0) + 1
        if st != "clean":
            stats["actionable"] += 1

        if sf == "actionable" and st == "clean":
            continue
        if sf not in ("all", "actionable") and st != sf:
            continue
        if df and not (rel_n.lower() == df or rel_n.lower().startswith(df + "/")):
            continue
        if q and q not in rel_n.lower():
            continue

        matched.append({
            "rel": ev["rel"],
            "status": st,
            "status_label": ev["status_label"],
            "is_text": ev["is_text"],
            "is_binary": ev["is_binary"],
            "has_base": ev["has_base"],
            "has_snapshot": ev["has_snapshot"],
            "source_layer": ev["source_layer"],
            "source_version": ev["source_version"],
            "parent_layer": ev["parent_layer"],
            "parent_version": ev["parent_version"],
            "conflict_count": ev["conflict_count"],
            "reason": ev["reason"],
        })

    matched.sort(key=lambda x: (_STATUS_RANK.get(x["status"], 9), x["rel"].lower()))

    mod_name = adopt_base._source_layer_meta(top, is_game=False)[0]
    p_meta = []
    for lay in parent_layers:
        nm, ver, is_g = adopt_base._source_layer_meta(lay, is_game=paths.is_under_game(lay))
        p_meta.append({"name": nm, "version": ver, "is_game": is_g})

    return {
        "ok": True,
        "root": top,
        "mod_name": mod_name,
        "parent_layers": p_meta,
        "stats": stats,
        "matched_count": len(matched),
        "items": matched[:lim],
    }


def detail_upstream_sync(rel, root=None):
    """获取单文件的详细差异对比、三方合并预览与核心对象增删摘要。"""
    rel_n, rerr = _safe_rel(rel)
    if rerr:
        return {"ok": False, "msg": rerr}

    top, parent_layers, err = _resolve_top_and_parents(root)
    if err:
        return {"ok": False, "msg": err}

    entry = adopt_base.get_entry(top, rel_n)
    ev = _evaluate_entry(top, rel_n, entry, parent_layers)
    if ev is None:
        return {"ok": False, "msg": "当前 submod 中不存在文件：" + rel_n}

    item = {
        "rel": ev["rel"],
        "status": ev["status"],
        "status_label": ev["status_label"],
        "is_text": ev["is_text"],
        "is_binary": ev["is_binary"],
        "has_base": ev["has_base"],
        "has_snapshot": ev["has_snapshot"],
        "source_layer": ev["source_layer"],
        "source_version": ev["source_version"],
        "parent_layer": ev["parent_layer"],
        "parent_version": ev["parent_version"],
        "conflict_count": ev["conflict_count"],
        "reason": ev["reason"],
        "diff_base_to_parent": "",
        "diff_base_to_mine": "",
        "diff_mine_to_parent": "",
        "diff_truncated": False,
        "merge": None,
        "object_summary": None,
    }

    if not ev["is_text"]:
        return {"ok": True, "item": item}

    mine_text = _decode_bytes(_read_bytes(ev["mine_path"]))
    parent_text = _decode_bytes(_read_bytes(ev["parent_path"])) if ev["parent_path"] else ""
    base_bytes = adopt_base.read_base_bytes(top, rel_n) if entry else None
    base_text = _decode_bytes(base_bytes) if base_bytes is not None else None

    trunc = False
    if ev["parent_path"]:
        d_mp, t_mp = _unified_diff(mine_text, parent_text, "MINE", "PARENT")
        item["diff_mine_to_parent"] = d_mp
        trunc = trunc or t_mp

    if base_text is not None:
        d_bm, t_bm = _unified_diff(base_text, mine_text, "BASE", "MINE")
        item["diff_base_to_mine"] = d_bm
        trunc = trunc or t_bm
        if ev["parent_path"]:
            d_bp, t_bp = _unified_diff(base_text, parent_text, "BASE", "PARENT")
            item["diff_base_to_parent"] = d_bp
            trunc = trunc or t_bp
            item["merge"] = ev.get("_merge") or merge3_text(base_text, mine_text, parent_text)
            item["object_summary"] = _extract_object_summary(rel_n, base_text, parent_text)
    elif ev["parent_path"]:
        item["object_summary"] = _extract_object_summary(rel_n, mine_text, parent_text)

    item["diff_truncated"] = trunc
    return {"ok": True, "item": item}


def _encode_target_bytes(rel_n, text, raw_bytes_fallback=None):
    """按 HOI4 编码规范编码写盘字节：仅 .yml 写 UTF-8 BOM，其余无 BOM。"""
    is_yml = rel_n.lower().endswith(".yml")
    if text is None:
        raw = raw_bytes_fallback or b""
        has_bom = raw.startswith(b"\xef\xbb\xbf")
        if is_yml and not has_bom:
            return b"\xef\xbb\xbf" + raw
        if not is_yml and has_bom:
            return raw[3:]
        return raw
    clean_txt = text.lstrip("\ufeff")
    body = clean_txt.encode("utf-8")
    return (b"\xef\xbb\xbf" + body) if is_yml else body


def apply_upstream_sync(rel, action, root=None, custom_text=None):
    """执行上游同步动作：keep_mine / mark_baseline / take_parent / apply_merge。"""
    rel_n, rerr = _safe_rel(rel)
    if rerr:
        return {"ok": False, "msg": rerr}

    act = (action or "").strip().lower()
    if act not in ("keep_mine", "mark_baseline", "take_parent", "apply_merge"):
        return {"ok": False, "msg": "未知操作：" + (action or "")}

    top, parent_layers, err = _resolve_top_and_parents(root)
    if err:
        return {"ok": False, "msg": err}

    mine_path = _rel_join(top, rel_n)
    parent_path, parent_root = _find_parent_file(rel_n, parent_layers)

    if act in ("keep_mine", "mark_baseline"):
        if not os.path.isfile(mine_path):
            return {"ok": False, "msg": "本地文件不存在：" + rel_n}
        if parent_path:
            adopt_base.record_adopt_base(
                top, rel_n, parent_path,
                src_root=parent_root,
                mode="sync_keep",
                overwrite=True,
                is_game=paths.is_under_game(parent_root),
            )
        else:
            adopt_base.remove_entry(top, rel_n)
        return {"ok": True, "action": act, "rel": rel_n, "need_reload": False, "msg": "已保留当前修改并刷新基线"}

    if not parent_path:
        return {"ok": False, "msg": "父层中找不到该文件（无法执行覆盖或合并）"}

    if act == "take_parent":
        os.makedirs(os.path.dirname(mine_path) or top, exist_ok=True)
        if os.path.isfile(mine_path):
            history.backup(mine_path)
            history.snapshot(mine_path)
        parent_raw = _read_bytes(parent_path)
        if _is_text_file(rel_n, parent_raw):
            payload = _encode_target_bytes(rel_n, None, raw_bytes_fallback=parent_raw)
        else:
            payload = parent_raw
        _atomic_write(mine_path, payload)
        state.changed()[mine_path] = rel_n.replace("/", os.sep)
        adopt_base.record_adopt_base(
            top, rel_n, parent_path,
            src_root=parent_root,
            mode="sync_parent",
            overwrite=True,
            is_game=paths.is_under_game(parent_root),
        )
        return {"ok": True, "action": act, "rel": rel_n, "need_reload": True, "msg": "已采用父层最新版本并刷新基线"}

    # apply_merge
    if not os.path.isfile(mine_path):
        return {"ok": False, "msg": "本地文件不存在：" + rel_n}
    mine_raw = _read_bytes(mine_path)
    if not _is_text_file(rel_n, mine_raw):
        return {"ok": False, "msg": "二进制文件不支持文本合并，请选择保留当前或采用父层"}

    if custom_text is not None:
        final_text = custom_text
        if re.search(r"(?m)^(<<<<<<<|>>>>>>>)\s", final_text):
            return {
                "ok": False,
                "code": "MERGE_CONFLICT",
                "msg": "合并文本仍包含未解决的冲突标记",
            }
    else:
        base_bytes = adopt_base.read_base_bytes(top, rel_n)
        if base_bytes is None:
            return {"ok": False, "msg": "缺少基线原文快照，无法执行自动三方合并"}
        mres = merge3_text(
            _decode_bytes(base_bytes),
            _decode_bytes(mine_raw),
            _decode_bytes(_read_bytes(parent_path)),
        )
        if mres["has_conflicts"]:
            return {
                "ok": False,
                "code": "MERGE_CONFLICT",
                "conflict_count": mres["conflict_count"],
                "msg": "存在 %d 处冲突块，请先解决冲突后再应用" % mres["conflict_count"],
            }
        final_text = mres["merged_text"]

    ext = os.path.splitext(rel_n.lower())[1]
    if ext in _BRACE_CHECK_EXTS and not braces_balanced(final_text):
        return {
            "ok": False,
            "code": "BRACE_UNBALANCED",
            "msg": "花括号未配平，已取消写盘",
        }

    payload = _encode_target_bytes(rel_n, final_text)
    history.backup(mine_path)
    history.snapshot(mine_path)
    _atomic_write(mine_path, payload)
    state.changed()[mine_path] = rel_n.replace("/", os.sep)
    adopt_base.record_adopt_base(
        top, rel_n, parent_path,
        src_root=parent_root,
        mode="sync_merge",
        overwrite=True,
        is_game=paths.is_under_game(parent_root),
    )
    return {"ok": True, "action": act, "rel": rel_n, "need_reload": True, "msg": "已应用三方合并并刷新基线"}
