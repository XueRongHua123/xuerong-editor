# -*- coding: utf-8 -*-
"""9-1 COW 接管基线账本（`.xuerong/adopt_base/`）。

在单文件写时接管（COW）或整目录接管把父层/原版文件拷入顶层可写 submod 时，
同步记录「接管那一刻的上游基线」：
  - 元数据索引：`<mod_root>/.xuerong/adopt_base/manifest.json`（UTF-8 无 BOM）
  - 原文快照池：`<mod_root>/.xuerong/adopt_base/blobs/<sha[:2]>/<sha>.blob`（内容寻址去重）

设计约束：
  1. 不保存盘符绝对路径，只记相对路径与来源层名称/版本号；
  2. 对同一相对路径（大小写不敏感）二次保存时默认不覆盖原基线，保证三方合并的
     base 始终锚定在最初接管时刻，仅在显式同步基线或强制覆盖接管时更新；
  3. 超过 MAX_SNAPSHOT_BYTES（4 MB）的大型二进制文件（如 provinces.bmp）只记 sha256
     与大小而不重复落盘 blob，避免磁盘翻倍，仍可准确检测父层是否变更；
  4. 位于 core 层，不反向依赖 model / api / 门面；全部文件操作使用 with 上下文管理器。
"""
import hashlib
import io
import json
import os
import re
import time

from xuerong.core.text import _atomic_write

META_DIR_NAME = ".xuerong"
BASE_SUBDIR = "adopt_base"
MANIFEST_NAME = "manifest.json"
BLOBS_SUBDIR = "blobs"
SCHEMA_VERSION = 1

# 超过 4 MB 的文件只记录 sha256 与大小，不落盘完整 blob 快照（防大地图 BMP 翻倍）
MAX_SNAPSHOT_BYTES = 4 * 1024 * 1024

_TEXT_EXTS = {
    ".txt", ".yml", ".yaml", ".csv", ".gui", ".gfx", ".mod",
    ".asset", ".sfx", ".json", ".md", ".shader", ".fxh", ".info",
}


def norm_rel(rel):
    """统一相对路径为正斜杠且去掉前导斜杠。"""
    s = (rel or "").replace("\\", "/").strip()
    while s.startswith("./"):
        s = s[2:]
    return s.lstrip("/")


def _rel_key(rel):
    return norm_rel(rel).lower()


def base_dir(mod_root):
    return os.path.join(os.path.abspath(mod_root), META_DIR_NAME, BASE_SUBDIR)


def manifest_path(mod_root):
    return os.path.join(base_dir(mod_root), MANIFEST_NAME)


def _blob_rel(sha):
    return "%s/%s/%s.blob" % (BLOBS_SUBDIR, sha[:2], sha)


def _blob_abs(mod_root, sha):
    return os.path.join(base_dir(mod_root), BLOBS_SUBDIR, sha[:2], sha + ".blob")


def file_sha256(path):
    """流式计算文件 sha256 与字节大小，返回 (hex_digest, size)。"""
    h = hashlib.sha256()
    size = 0
    with io.open(path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
            size += len(chunk)
    return h.hexdigest(), size


def _is_text_rel(rel):
    ext = os.path.splitext(norm_rel(rel).lower())[1]
    return ext in _TEXT_EXTS


def _source_layer_meta(src_root, is_game=None):
    """读取来源层展示名与版本号（绝不写入绝对路径）。"""
    if not src_root:
        return ("Hearts of Iron IV" if is_game else ""), "", bool(is_game)
    ab = os.path.abspath(src_root)
    if is_game is True:
        return "Hearts of Iron IV", "", True
    desc_path = os.path.join(ab, "descriptor.mod")
    name = ""
    ver = ""
    if os.path.isfile(desc_path):
        try:
            with io.open(desc_path, encoding="utf-8-sig", errors="replace") as fh:
                txt = fh.read()
            m_name = re.search(r'(?m)^\s*name\s*=\s*"([^"]*)"', txt)
            m_ver = re.search(r'(?m)^\s*version\s*=\s*"([^"]*)"', txt)
            if m_name:
                name = m_name.group(1).strip()
            if m_ver:
                ver = m_ver.group(1).strip()
        except Exception:
            pass
    elif is_game is None:
        # 没 descriptor.mod 且含 hoi4.exe / common+history 目录时视作游戏本体
        if os.path.isfile(os.path.join(ab, "hoi4.exe")):
            return "Hearts of Iron IV", "", True
    if not name:
        name = os.path.basename(ab.rstrip("\\/")) or "parent"
    return name, ver, bool(is_game)


def load_manifest(mod_root):
    """读取 manifest.json；不存在或损坏时返回空骨架。"""
    empty = {"schema": SCHEMA_VERSION, "updated_at": 0, "entries": {}}
    if not mod_root or not os.path.isdir(mod_root):
        return empty
    mp = manifest_path(mod_root)
    if not os.path.isfile(mp):
        return empty
    try:
        with io.open(mp, encoding="utf-8", errors="replace") as fh:
            data = json.load(fh)
        if not isinstance(data, dict) or not isinstance(data.get("entries"), dict):
            return empty
        data.setdefault("schema", SCHEMA_VERSION)
        data.setdefault("updated_at", 0)
        return data
    except Exception:
        return empty


def save_manifest(mod_root, data):
    """原子写回 manifest.json（无 BOM UTF-8）。"""
    mp = manifest_path(mod_root)
    os.makedirs(os.path.dirname(mp), exist_ok=True)
    payload = {
        "schema": SCHEMA_VERSION,
        "updated_at": int(time.time()),
        "entries": data.get("entries") or {},
    }
    raw = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
    _atomic_write(mp, raw)
    return mp


def _store_blob_if_needed(mod_root, src_path, sha, size):
    """当文件大小不超过阈值时落盘去重 blob，返回 (stored, blob_rel_or_empty)。"""
    if size > MAX_SNAPSHOT_BYTES:
        return False, ""
    bp = _blob_abs(mod_root, sha)
    if not os.path.isfile(bp):
        os.makedirs(os.path.dirname(bp), exist_ok=True)
        with io.open(src_path, "rb") as rf:
            raw = rf.read()
        _atomic_write(bp, raw)
    return True, _blob_rel(sha)


def _infer_src_root(src_path, rel):
    """当调用方未传 src_root 时，根据 src_path 与 rel 反推来源层根目录。"""
    if not src_path or not rel:
        return None
    ab_src = os.path.abspath(src_path)
    parts = [p for p in norm_rel(rel).split("/") if p]
    cur = ab_src
    for part in reversed(parts):
        base = os.path.basename(cur)
        if base.lower() != part.lower():
            return None
        cur = os.path.dirname(cur)
    return cur if cur and os.path.isdir(cur) else None


def record_adopt_base(
    top_root,
    rel,
    src_path,
    src_root=None,
    mode="cow",
    overwrite=False,
    is_game=None,
):
    """记录单条 COW 接管基线。

    - 若同 rel 已有记录且 overwrite=False，保持原基线不动，返回 {"ok": True, "kept": True, "entry": ...}。
    - 若源与目标相同（自己拷自己）或文件不存在，安全跳过并返回 ok=False。
    """
    if not top_root or not rel or not src_path:
        return {"ok": False, "msg": "参数不完整"}
    rel_n = norm_rel(rel)
    if not rel_n or rel_n.startswith(META_DIR_NAME + "/"):
        return {"ok": False, "msg": "无效相对路径"}
    if not os.path.isfile(src_path):
        return {"ok": False, "msg": "源文件不存在"}

    ab_top = os.path.abspath(top_root)
    if not src_root:
        src_root = _infer_src_root(src_path, rel_n)
    if src_root and os.path.normcase(os.path.abspath(src_root)) == os.path.normcase(ab_top):
        return {"ok": False, "msg": "源层与目标层相同，跳过记录"}

    try:
        key = _rel_key(rel_n)
        manifest = load_manifest(ab_top)
        entries = manifest["entries"]
        if key in entries and not overwrite:
            return {"ok": True, "kept": True, "entry": entries[key]}

        sha, size = file_sha256(src_path)
        stored, brel = _store_blob_if_needed(ab_top, src_path, sha, size)
        layer_name, layer_ver, layer_game = _source_layer_meta(src_root, is_game=is_game)
        entry = {
            "rel": rel_n,
            "base_sha256": sha,
            "size": size,
            "is_text": _is_text_rel(rel_n),
            "snapshot_stored": stored,
            "blob": brel,
            "source_layer": layer_name,
            "source_version": layer_ver,
            "source_is_game": layer_game,
            "mode": mode or "cow",
            "adopted_at": int(time.time()),
        }
        entries[key] = entry
        save_manifest(ab_top, manifest)
        return {"ok": True, "kept": False, "entry": entry}
    except Exception as e:
        return {"ok": False, "msg": str(e)}


def record_adopt_batch(
    top_root,
    items,
    src_root=None,
    mode="adopt_dir",
    overwrite=False,
    is_game=None,
):
    """批量记录整目录接管基线，仅写盘一次 manifest.json。

    items: 可迭代的 (rel, src_path) 二元组。
    """
    if not top_root or not items:
        return {"ok": True, "recorded": 0, "kept": 0, "skipped": 0}
    ab_top = os.path.abspath(top_root)
    if src_root and os.path.normcase(os.path.abspath(src_root)) == os.path.normcase(ab_top):
        return {"ok": False, "msg": "源层与目标层相同", "recorded": 0, "kept": 0, "skipped": 0}

    try:
        manifest = load_manifest(ab_top)
        entries = manifest["entries"]
        layer_name, layer_ver, layer_game = _source_layer_meta(src_root, is_game=is_game)
        now_ts = int(time.time())
        recorded = 0
        kept = 0
        skipped = 0

        for rel, src_path in items:
            rel_n = norm_rel(rel)
            if not rel_n or rel_n.startswith(META_DIR_NAME + "/") or not src_path or not os.path.isfile(src_path):
                skipped += 1
                continue
            key = _rel_key(rel_n)
            if key in entries and not overwrite:
                kept += 1
                continue
            sha, size = file_sha256(src_path)
            stored, brel = _store_blob_if_needed(ab_top, src_path, sha, size)
            entries[key] = {
                "rel": rel_n,
                "base_sha256": sha,
                "size": size,
                "is_text": _is_text_rel(rel_n),
                "snapshot_stored": stored,
                "blob": brel,
                "source_layer": layer_name,
                "source_version": layer_ver,
                "source_is_game": layer_game,
                "mode": mode or "adopt_dir",
                "adopted_at": now_ts,
            }
            recorded += 1

        if recorded > 0:
            save_manifest(ab_top, manifest)
        return {"ok": True, "recorded": recorded, "kept": kept, "skipped": skipped}
    except Exception as e:
        return {"ok": False, "msg": str(e), "recorded": 0, "kept": 0, "skipped": 0}


def get_entry(mod_root, rel):
    """按相对路径（大小写不敏感）查询单条基线记录，不存在返回 None。"""
    if not mod_root or not rel:
        return None
    entries = load_manifest(mod_root).get("entries") or {}
    return entries.get(_rel_key(rel))


def read_base_bytes(mod_root, rel):
    """读取已保存的基线原文快照字节；无记录或未落盘快照时返回 None。"""
    ent = get_entry(mod_root, rel)
    if not ent or not ent.get("snapshot_stored") or not ent.get("blob"):
        return None
    bp = os.path.join(base_dir(mod_root), ent["blob"].replace("/", os.sep))
    if not os.path.isfile(bp):
        return None
    try:
        with io.open(bp, "rb") as fh:
            return fh.read()
    except Exception:
        return None


def remove_entry(mod_root, rel):
    """从 manifest.json 删除某条基线记录（保留去重 blob 供其他路径复用）。"""
    if not mod_root or not rel:
        return False
    ab_top = os.path.abspath(mod_root)
    manifest = load_manifest(ab_top)
    entries = manifest.get("entries") or {}
    key = _rel_key(rel)
    if key not in entries:
        return False
    del entries[key]
    save_manifest(ab_top, manifest)
    return True
