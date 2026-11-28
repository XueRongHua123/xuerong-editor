# -*- coding: utf-8 -*-
"""map/ 目录格式体检。

把「游戏只肯在 error.log 里说的话」提前在本地说完（HOI4 wiki /Map_modding 的硬约束）。
每一项都对应一条真实崩点，不是风格建议。

用法：
    python work/qa/map_diag.py <map目录>
    from map_diag import diagnose; r = diagnose(map_dir)   # r["items"] 逐项结果

结果结构：
    {"ok": bool, "items": [{"id","level","title","detail"}...], "summary": {...}}
level: PASS / WARN / FAIL
"""
import io
import os
import csv
import re
import struct

try:
    import numpy as np
    from PIL import Image
except Exception:                                    # pragma: no cover
    np = None
    Image = None

MAX_PIXELS = 13238272          # wiki: 总像素上限，超过引擎直接拒
LAND_CONTINENT_MIN = 1


# ---------------------------------------------------------------- BMP 读取

def _bmp_info(path):
    """只读头，不解像素。返回 dict 或 None。"""
    try:
        with io.open(path, "rb") as f:
            head = f.read(54)
    except Exception:
        return None
    if len(head) < 54 or head[:2] != b"BM":
        return None
    size, _r1, _r2, off = struct.unpack("<IHHI", head[2:14])
    dib = struct.unpack("<IiiHHIIiiII", head[14:54])
    bmp_bytes = struct.unpack("<I", head[34:38])[0]
    return {"size": size, "offset": off, "dib_size": dib[0],
            "w": dib[1], "h": dib[2], "bpp": dib[4],
            "compression": dib[5], "data_bytes": bmp_bytes,
            "clr_used": dib[9], "file": path}


def _bmp_pixels(path):
    """读像素。24 位返回 (h, w, 3) RGB；8 位返回 (h, w) 索引值。"""
    info = _bmp_info(path)
    if info is None:
        return None
    if Image is not None:
        with Image.open(path) as im:
            a = np.array(im)
        if info["bpp"] == 8:
            return a.astype(np.uint8)
        if a.ndim == 2:
            return np.stack([a, a, a], axis=2).astype(np.uint8)
        return a[:, :, :3].astype(np.uint8)
    # 兜底：无 Pillow 时手解 24 位
    if info["bpp"] != 24:
        return None
    with io.open(path, "rb") as f:
        f.seek(info["offset"])
        raw = f.read()
    w, h = info["w"], abs(info["h"])
    row = (w * 3 + 3) // 4 * 4
    buf = np.frombuffer(raw[:row * h], dtype=np.uint8).reshape(h, row)[:, :w * 3]
    rgb = buf.reshape(h, w, 3)
    return rgb[::-1] if info["h"] > 0 else rgb


# ---------------------------------------------------------------- 文本解析

def _read_text(path):
    try:
        with io.open(path, "r", encoding="utf-8", errors="replace", newline="") as f:
            return f.read()
    except Exception:
        return None


def _parse_definition(path):
    """返回 (rows, errors)。rows = [(id, r, g, b, type, coastal, terrain, continent)]"""
    errs = []
    rows = []
    txt = _read_text(path)
    if txt is None:
        return None, ["读不到 definition.csv"]
    if "\r\n" not in txt:
        errs.append("整份文件没有 CRLF 行尾（HOI4 只认 Windows 换行，"
                    "LF 会让每行的 continent 列失效，报 prov N has no continent）")
    for i, line in enumerate(txt.splitlines(), 1):
        s = line.strip().lstrip("\ufeff")
        if not s or s.startswith("#"):
            continue
        cols = s.split(";")
        if len(cols) < 8:
            errs.append("第 %d 行只有 %d 列（要 8 列：id;r;g;b;type;coastal;terrain;continent）"
                        % (i, len(cols)))
            continue
        try:
            rows.append((int(cols[0]), int(cols[1]), int(cols[2]), int(cols[3]),
                         cols[4].strip().lower(), cols[5].strip().lower(),
                         cols[6].strip().lower(), int(cols[7])))
        except Exception:
            errs.append("第 %d 行有非数字字段：%s" % (i, s[:60]))
    return rows, errs


def _parse_continents(path):
    """解析 continent.txt，返回 (names, errors)。只认 `continents = { a b c }`。

    也会认出欧洲那种 `europe = { 1 }` 的错写法并单独报。
    """
    errs = []
    names = []
    txt = _read_text(path)
    if txt is None:
        return None, ["读不到 continent.txt"]
    body = None
    depth = 0
    cur = []
    for ch in txt:
        if ch == "{":
            depth += 1
            if depth == 1:
                cur = []
            continue
        if ch == "}":
            depth -= 1
            if depth == 0:
                body = "".join(cur)
                break
            continue
        if depth >= 1:
            cur.append(ch)
    if body is None:
        return None, ["continent.txt 里找不到最外层 { }"]
    if "=" in body:
        errs.append("continents 块里出现了 `名字 = { ... }` 写法；"
                    "HOI4 要的是纯列表 `continents = { europe asia ... }`，"
                    "ID 按出现顺序从 1 开始")
    for tok in body.replace("\t", " ").replace("\n", " ").split():
        if tok in ("=", "{", "}"):
            continue
        names.append(tok)
    return names, errs


def _parse_regions(map_dir):
    """扫 strategicregions / supplyareas，返回 (prov_in_sr, prov_in_supply)。"""
    sr = set()
    sup = set()
    d = os.path.join(map_dir, "strategicregions")
    if os.path.isdir(d):
        for fn in os.listdir(d):
            if not fn.lower().endswith(".txt"):
                continue
            txt = _read_text(os.path.join(d, fn)) or ""
            i = txt.find("provinces")
            if i < 0:
                continue
            seg = txt[i:]
            b = seg.find("{")
            e = seg.find("}", b)
            for tok in seg[b + 1:e].replace("\n", " ").split():
                if tok.isdigit():
                    sr.add(int(tok))
    d = os.path.join(map_dir, "supplyareas")
    if os.path.isdir(d):
        for fn in os.listdir(d):
            if not fn.lower().endswith(".txt"):
                continue
            txt = _read_text(os.path.join(d, fn)) or ""
            i = txt.find("states")
            if i < 0:
                continue
            seg = txt[i:]
            b = seg.find("{")
            e = seg.find("}", b)
            for tok in seg[b + 1:e].replace("\n", " ").split():
                if tok.isdigit():
                    sup.add(int(tok))
    return sr, sup


# ---------------------------------------------------------------- 主检查

TEXTS = ("positions.txt", "continent.txt", "default.map")


def diagnose(map_dir):
    items = []
    add = lambda i, lv, t, d="": items.append(
        {"id": i, "level": lv, "title": t, "detail": d})

    if not os.path.isdir(map_dir):
        add(0, "FAIL", "map 目录不存在", map_dir)
        return {"ok": False, "items": items, "summary": {"fail": 1, "warn": 0, "pass": 0}}

    # 1 default.map
    dm = os.path.join(map_dir, "default.map")
    txt = _read_text(dm) or ""
    need = ("definitions", "provinces", "positions", "terrain", "rivers",
            "heightmap", "tree_definition", "continent", "adjacencies")
    missing = [k for k in need if (k + " =") not in txt]
    if not txt:
        add(1, "FAIL", "缺 default.map", "文件映射表不存在，游戏会退回原版路径")
    elif missing:
        add(1, "FAIL", "default.map 缺键", "缺：" + ", ".join(missing))
    else:
        add(1, "PASS", "default.map 键齐全")

    # 2 provinces.bmp 尺寸/位深
    pb = os.path.join(map_dir, "provinces.bmp")
    pinfo = _bmp_info(pb) if os.path.isfile(pb) else None
    if pinfo is None:
        add(2, "FAIL", "provinces.bmp 缺失或不是 BMP", pb)
        return {"ok": False, "items": items,
                "summary": {"fail": 1, "warn": 0, "pass": len(items) - 1}}
    w, h = pinfo["w"], abs(pinfo["h"])
    problems = []
    if pinfo["bpp"] != 24:
        problems.append("位深 %d（必须 24，32 位会报 We do not support bitdepth at 32）"
                        % pinfo["bpp"])
    if pinfo["compression"] != 0:
        problems.append("带压缩（compression=%d）" % pinfo["compression"])
    if w % 256 or h % 256:
        problems.append("尺寸 %dx%d 不是 256 的倍数" % (w, h))
    if w * h > MAX_PIXELS:
        problems.append("总像素 %d 超过上限 %d" % (w * h, MAX_PIXELS))
    if problems:
        add(2, "FAIL", "provinces.bmp 头不合规", "；".join(problems))
    else:
        add(2, "PASS", "provinces.bmp 头合规", "%dx%d / 24 位" % (w, h))

    # 3 其它位图位深
    # trees.bmp 原版是 1650x600，本来就不跟地图同尺寸，只查位深
    others = {"heightmap.bmp": (8, 1.0), "terrain.bmp": (8, 1.0),
              "rivers.bmp": (8, 1.0), "cities.bmp": (8, 1.0),
              "trees.bmp": (8, None), "world_normal.bmp": (24, 0.5)}
    bad = []
    missing_bmp = []
    for name, (bpp, scale) in others.items():
        p = os.path.join(map_dir, name)
        if not os.path.isfile(p):
            missing_bmp.append(name)
            continue
        inf = _bmp_info(p)
        if inf is None:
            bad.append("%s 不是 BMP" % name)
            continue
        if inf["bpp"] != bpp:
            bad.append("%s 位深 %d（要 %d）" % (name, inf["bpp"], bpp))
        if scale is None:
            continue
        ew, eh = int(w * scale), int(h * scale)
        if (inf["w"], abs(inf["h"])) != (ew, eh):
            bad.append("%s 尺寸 %dx%d（应与 provinces 同源 %dx%d）"
                       % (name, inf["w"], abs(inf["h"]), ew, eh))
    if missing_bmp:
        add(3, "FAIL", "缺位图", "缺：" + ", ".join(missing_bmp))
    elif bad:
        add(3, "FAIL", "位图位深/尺寸不合规", "；".join(bad))
    else:
        add(3, "PASS", "其余位图位深与尺寸正确")

    # 4 definition.csv
    rows, derr = _parse_definition(os.path.join(map_dir, "definition.csv"))
    if rows is None:
        add(4, "FAIL", "definition.csv 不可读", "；".join(derr))
        rows = []
        derr = []
    else:
        if derr:
            add(4, "FAIL", "definition.csv 格式问题", "；".join(derr[:4]))
        else:
            add(4, "PASS", "definition.csv 列数与行尾正确", "%d 行" % len(rows))

    # 5 省 id 连续
    ids = [r[0] for r in rows]
    if ids:
        gaps = [i for i in range(0, max(ids) + 1) if i not in set(ids)]
        if gaps:
            add(5, "FAIL", "省 id 有缺口",
                "缺口 %d 个，前几个：%s（缺口会让后面所有省属性错位到下一个省）"
                % (len(gaps), gaps[:8]))
        else:
            add(5, "PASS", "省 id 从 0 连续", "0..%d 共 %d 个" % (max(ids), len(ids)))

    # 6 颜色唯一
    cols = {}
    dup = []
    for r in rows:
        if r[0] == 0:
            continue
        key = (r[1], r[2], r[3])
        if key in cols:
            dup.append("%s = 省 %d 与省 %d" % (";".join(map(str, key)), cols[key], r[0]))
        else:
            cols[key] = r[0]
    if dup:
        add(6, "FAIL", "definition 颜色重复", "；".join(dup[:4]))
    else:
        add(6, "PASS", "definition 颜色唯一", "%d 个省" % len(cols))

    # 7 provinces.bmp 逐像素：孤儿色 / 空省
    pix = _bmp_pixels(pb)
    if pix is not None:
        flat = pix.reshape(-1, 3) if pix.ndim == 3 else None
        if flat is not None:
            uniq, counts = np.unique(flat, axis=0, return_counts=True)
            seen = {(int(c[0]), int(c[1]), int(c[2])): int(n)
                    for c, n in zip(uniq, counts)}
            orphan = [c for c in seen if c not in cols and c != (0, 0, 0)]
            if orphan:
                add(7, "FAIL", "provinces.bmp 有 definition 里没有的颜色",
                    "%d 种，前几个 %s（游戏会自动补成 land 省并报 prov N has no continent）"
                    % (len(orphan), orphan[:4]))
            else:
                add(7, "PASS", "provinces.bmp 每个颜色都有 definition 条目")
            empty = [pid for key, pid in cols.items() if seen.get(key, 0) == 0]
            if empty:
                add(8, "FAIL", "definition 里有的省在图上没有像素",
                    "%d 个，前几个 %s（报 Province X has no pixels）"
                    % (len(empty), empty[:6]))
            else:
                add(8, "PASS", "definition 每个省都有像素")
            # 海省存在性
            sea_n = sum(1 for r in rows if r[4] == "sea")
            black = seen.get((0, 0, 0), 0)
            if sea_n == 0 and black:
                add(9, "FAIL", "没有 sea 省，但图上有 %d 个黑色像素" % black,
                    "provinces.bmp 的 (0,0,0) 不是省 0，而是一个没定义的颜色；"
                    "游戏会把它补成 land 省，海变成陆地")
            elif sea_n == 0:
                add(9, "FAIL", "没有任何 sea 省", "海必须先成省，否则海军/港口无法工作")
            else:
                add(9, "PASS", "海省存在", "%d 个 sea 省" % sea_n)

    # 10 大洲
    cnames, cerr = _parse_continents(os.path.join(map_dir, "continent.txt"))
    n_cont = len(cnames or [])
    if cnames is None:
        add(10, "FAIL", "continent.txt 不可读", "；".join(cerr))
        cnames, n_cont = [], 0
    elif cerr:
        add(10, "FAIL", "continent.txt 写法不合规", "；".join(cerr))
    else:
        add(10, "PASS", "continent.txt 格式正确", "%d 个洲：%s" % (n_cont, ", ".join(cnames[:8])))

    zero = [r[0] for r in rows
            if r[0] != 0 and r[4] != "sea" and r[7] < LAND_CONTINENT_MIN]
    over = [r[0] for r in rows if r[7] > n_cont]
    if zero:
        add(11, "FAIL", "陆省大洲为 0",
            "%d 个，前几个 %s（error.log 报 prov N has no continent，MAP_ERROR 会直接拦加载）"
            % (len(zero), zero[:6]))
    elif over:
        add(11, "FAIL", "陆省大洲超出 continent.txt 的洲数",
            "%d 个，前几个 %s（只有 %d 个洲）" % (len(over), over[:6], n_cont))
    else:
        add(11, "PASS", "陆省大洲都在 1..%d" % n_cont)

    # 12 战略区覆盖
    sr, _sup = _parse_regions(map_dir)
    land_ids = [r[0] for r in rows if r[4] != "sea" and r[0] != 0]
    uncovered = [i for i in land_ids if i not in sr]
    if uncovered:
        add(12, "FAIL", "有省不在任何战略区",
            "%d 个，前几个 %s（province 没有战略区会让游戏崩）"
            % (len(uncovered), uncovered[:6]))
    else:
        add(12, "PASS", "所有陆省都归属了战略区", "%d 个省" % len(land_ids))

    # 13-15 索引图语义方向
    #
    # 这三张 8 位图都是「用索引表达语义」，索引写反不会报错，只会让引擎把海当陆。
    # 方向是按省份类型做面积统计反解出来的（原版 + ES 双向验证）：
    #   rivers.bmp  255 = 陆地，254 = 海洋，3/4/6/11 = 河
    #   terrain.bmp 15  = 海洋，0 = plains，1 = forest，2 = hills，11 = mountain
    #   cities.bmp  15  = 无城市，0/1/2 = 有城市（对应 cities.txt 的 color_group）
    _prov = _bmp_pixels(os.path.join(map_dir, "provinces.bmp"))
    if _prov is not None and _prov.ndim == 3 and rows:
        _key = (_prov[:, :, 0].astype(np.int32) << 16) | \
               (_prov[:, :, 1].astype(np.int32) << 8) | _prov[:, :, 2].astype(np.int32)
        _lut = np.zeros(1 << 24, dtype=np.uint8)
        for r in rows:
            if r[0] == 0:
                continue
            if not (0 <= r[1] <= 255 and 0 <= r[2] <= 255 and 0 <= r[3] <= 255):
                continue
            c = (r[1] << 16) | (r[2] << 8) | r[3]
            if r[4] == "land":
                _lut[c] = 1
            elif r[4] == "sea":
                _lut[c] = 2
        _cls = _lut[_key]
        _land_m = (_cls == 1)
        _sea_m = (_cls == 2)

        _rv = _bmp_pixels(os.path.join(map_dir, "rivers.bmp"))
        if _rv is None or _rv.ndim != 2:
            add(13, "WARN", "rivers.bmp 读不到，跳过语义检查")
        else:
            lp = (_rv[_land_m] == 255).sum() / max(1, int(_land_m.sum()))
            sp = (_rv[_sea_m] == 254).sum() / max(1, int(_sea_m.sum()))
            if lp < 0.9 or sp < 0.9:
                add(13, "FAIL", "rivers.bmp 海陆方向反了",
                    "陆地像素里 255 只占 %.0f%%，海洋像素里 254 只占 %.0f%%"
                    "（255=陆、254=海；写反等于全图都是海）" % (lp * 100, sp * 100))
            else:
                add(13, "PASS", "rivers.bmp 方向正确",
                    "陆地 255 占 %.0f%% / 海洋 254 占 %.0f%%" % (lp * 100, sp * 100))

        _tr = _bmp_pixels(os.path.join(map_dir, "terrain.bmp"))
        if _tr is None or _tr.ndim != 2:
            add(14, "WARN", "terrain.bmp 读不到，跳过语义检查")
        else:
            sp = (_tr[_sea_m] == 15).sum() / max(1, int(_sea_m.sum()))
            if sp < 0.9:
                add(14, "FAIL", "terrain.bmp 海不是索引 15",
                    "海洋像素里 15 只占 %.0f%%（15=(8,31,130) 深蓝=海）" % (sp * 100))
            else:
                add(14, "PASS", "terrain.bmp 海是索引 15", "占 %.0f%%" % (sp * 100))

        _ct = _bmp_pixels(os.path.join(map_dir, "cities.bmp"))
        if _ct is None or _ct.ndim != 2:
            add(15, "WARN", "cities.bmp 读不到，跳过语义检查")
        else:
            none_p = (_ct == 15).sum() / _ct.size
            if none_p < 0.5:
                add(15, "FAIL", "cities.bmp 大部分不是 15（无城市）",
                    "15 只占 %.0f%% —— 索引 0 是「有城市」，整图 0 == 整图都是城市区"
                    % (none_p * 100))
            else:
                add(15, "PASS", "cities.bmp 以 15（无城市）为主",
                    "15 占 %.0f%%" % (none_p * 100))
    else:
        add(13, "WARN", "缺 provinces.bmp / definition，跳过 bmp 语义检查")

    # 16 补给节点：第一列是节点等级，恒为 1
    _snp = os.path.join(map_dir, "supply_nodes.txt")
    if os.path.isfile(_snp):
        _sn = [ln.split() for ln in (_read_text(_snp) or "").splitlines() if ln.strip()]
        _bad = [f for f in _sn if len(f) != 2 or f[0] != "1"]
        if _bad:
            add(16, "FAIL", "supply_nodes.txt 第一列不是恒为 1",
                "第一列是节点等级（原版 727 行、ES 1822 行全是 1），"
                "写州号会变成等级 1/2/3/4。前几个：%s" % (_bad[:3],))
        else:
            add(16, "PASS", "supply_nodes.txt 格式正确", "%d 行" % len(_sn))
    else:
        add(16, "WARN", "没有 supply_nodes.txt")

    # 17 州 ID 连续性（当上级 mod 声明 replace_path="history/states" 且存在 history/states/ 时）
    _mod_dir = os.path.dirname(os.path.abspath(map_dir))
    _desc_p = os.path.join(_mod_dir, "descriptor.mod")
    _states_dir = os.path.join(_mod_dir, "history", "states")
    _desc_txt = _read_text(_desc_p) if os.path.isfile(_desc_p) else None
    _has_state_rp = bool(
        _desc_txt and re.search(
            r'(?im)^\s*replace_path\s*=\s*"?history[/\\]states"?',
            re.sub(r'#[^\r\n]*', '', _desc_txt),
        )
    )
    if _has_state_rp and os.path.isdir(_states_dir):
        _sids = []
        for _fn in sorted(os.listdir(_states_dir)):
            if not _fn.lower().endswith(".txt"):
                continue
            _stxt = _read_text(os.path.join(_states_dir, _fn)) or ""
            if not re.search(r'(?m)^\s*state\s*=\s*\{', _stxt):
                continue
            for _m in re.finditer(r'(?m)^\s*id\s*=\s*(\d+)', _stxt):
                _sids.append(int(_m.group(1)))
        if not _sids:
            add(17, "FAIL", "history/states 声明了 replace_path 但无有效州文件",
                "会触发 读取地图失败 / PHYSFS_swapULE64 崩溃")
        else:
            _sid_set = set(_sids)
            _max_sid = max(_sid_set)
            _sgaps = [i for i in range(1, _max_sid + 1) if i not in _sid_set]
            if _sgaps:
                add(17, "FAIL", "history/states 州 ID 不连续",
                    "共有 %d 个州，最大 ID=%d，缺口 %d 个（前几个 %s）—— "
                    "replace_path=\"history/states\" 下断号会触发 读取地图失败 / PHYSFS_swapULE64 崩溃"
                    % (len(_sid_set), _max_sid, len(_sgaps), _sgaps[:8]))
            elif len(_sids) != len(_sid_set):
                add(17, "FAIL", "history/states 存在重复州 ID",
                    "共 %d 条州定义，仅 %d 个唯一 ID" % (len(_sids), len(_sid_set)))
            else:
                add(17, "PASS", "history/states 州 ID 从 1 连续",
                    "1..%d 共 %d 个" % (_max_sid, len(_sid_set)))

    # 18 weatherpositions.txt 规范（第 4 列 small/big，第 0 列在有效战略区 ID 集合内）
    _wpp = os.path.join(map_dir, "weatherpositions.txt")
    if os.path.isfile(_wpp):
        _sr_dir = os.path.join(map_dir, "strategicregions")
        _valid_sr = set()
        if os.path.isdir(_sr_dir):
            for _fn in sorted(os.listdir(_sr_dir)):
                if not _fn.lower().endswith(".txt"):
                    continue
                _rtxt = _read_text(os.path.join(_sr_dir, _fn)) or ""
                if not re.search(r'(?m)^\s*strategic_region\s*=\s*\{', _rtxt):
                    continue
                _rm = re.search(r'(?m)^\s*id\s*=\s*(\d+)', _rtxt)
                if _rm:
                    _valid_sr.add(int(_rm.group(1)))
        _wp_rows = 0
        _bad_kinds = []
        _bad_ids = []
        _bad_fmt = []
        for _ln in (_read_text(_wpp) or "").splitlines():
            _s = _ln.strip()
            if not _s or _s.startswith("#"):
                continue
            _wp_rows += 1
            _cols = _s.split(";")
            if len(_cols) < 5:
                _bad_fmt.append(_s[:40])
                continue
            _kind = _cols[4].strip().lower()
            if _kind not in ("small", "big"):
                _bad_kinds.append(_cols[4].strip())
            try:
                _rid = int(_cols[0].strip())
                if _valid_sr and _rid not in _valid_sr:
                    _bad_ids.append(_rid)
            except Exception:
                _bad_fmt.append(_s[:40])
        if _bad_kinds or _bad_ids or _bad_fmt:
            _parts = []
            if _bad_kinds:
                _parts.append("第 4 列应为 small/big，发现 %s" % (_bad_kinds[:4],))
            if _bad_ids:
                _parts.append("战略区 ID 越界 %d 条（前几个 %s）" % (len(_bad_ids), _bad_ids[:6]))
            if _bad_fmt:
                _parts.append("格式异常 %s" % (_bad_fmt[:3],))
            add(18, "WARN", "weatherpositions.txt 存在不规范条目", "；".join(_parts))
        else:
            add(18, "PASS", "weatherpositions.txt 规范正确", "%d 行" % _wp_rows)

    # 19 州不跨战略区（当上级 mod 存在 history/states/*.txt 且存在 map/strategicregions/*.txt）
    _sr_dir19 = os.path.join(map_dir, "strategicregions")
    if os.path.isdir(_states_dir) and os.path.isdir(_sr_dir19):
        _sr_files19 = [fn for fn in sorted(os.listdir(_sr_dir19)) if fn.lower().endswith(".txt")]
        _st_files19 = [fn for fn in sorted(os.listdir(_states_dir)) if fn.lower().endswith(".txt")]
        if _sr_files19 and _st_files19:
            _prov_to_sr19 = {}
            for _fn in _sr_files19:
                _rtxt = re.sub(r'#[^\r\n]*', '', _read_text(os.path.join(_sr_dir19, _fn)) or "")
                if not re.search(r'(?m)^\s*strategic_region\s*=\s*\{', _rtxt):
                    continue
                _rm = re.search(r'(?m)^\s*id\s*=\s*(\d+)', _rtxt)
                if not _rm:
                    continue
                _rid = int(_rm.group(1))
                _pm = re.search(r'\bprovinces\s*=\s*\{([^}]*)\}', _rtxt)
                if _pm:
                    for _tok in _pm.group(1).split():
                        if _tok.isdigit():
                            _pid = int(_tok)
                            if _pid > 0 and _pid not in _prov_to_sr19:
                                _prov_to_sr19[_pid] = _rid
            _checked_states19 = 0
            _cross_states19 = []
            for _fn in _st_files19:
                _stxt = re.sub(r'#[^\r\n]*', '', _read_text(os.path.join(_states_dir, _fn)) or "")
                if not re.search(r'(?m)^\s*state\s*=\s*\{', _stxt):
                    continue
                _sm = re.search(r'(?m)^\s*id\s*=\s*(\d+)', _stxt)
                _sid = int(_sm.group(1)) if _sm else 0
                _pm = re.search(r'\bprovinces\s*=\s*\{([^}]*)\}', _stxt)
                if not _pm:
                    continue
                _checked_states19 += 1
                _rids = sorted({
                    _prov_to_sr19[int(_tok)]
                    for _tok in _pm.group(1).split()
                    if _tok.isdigit() and int(_tok) in _prov_to_sr19
                })
                if len(_rids) >= 2:
                    _cross_states19.append((_sid, _rids))
            if _prov_to_sr19 and _checked_states19 > 0:
                if _cross_states19:
                    _sample = ", ".join(
                        "州 %d→战略区%s" % (s, rs) for s, rs in _cross_states19[:4]
                    )
                    add(19, "FAIL", "存在跨多个战略区的州",
                        "共 %d 个州跨越 2 个及以上战略区（%s）—— "
                        "会触发 MAP_ERROR / 读取地图失败"
                        % (len(_cross_states19), _sample))
                else:
                    add(19, "PASS", "州与战略区归属一致（无跨区州）",
                        "已校验 %d 个州，均不跨战略区" % _checked_states19)

    # 20 禁止跨地图东西/南北接缝的包裹省（同时接触 x=0 与 x=w-1，或 y=0 与 y=h-1）
    if pix is not None and pix.ndim == 3 and pix.shape[0] > 1 and pix.shape[1] > 1:
        _k20 = ((pix[:, :, 0].astype(np.int32) << 16)
                | (pix[:, :, 1].astype(np.int32) << 8)
                | pix[:, :, 2].astype(np.int32))
        _lr_wrap = sorted(set(np.unique(_k20[:, 0]).tolist()) & set(np.unique(_k20[:, -1]).tolist()))
        _tb_wrap = sorted(set(np.unique(_k20[0, :]).tolist()) & set(np.unique(_k20[-1, :]).tolist()))
        _wrap_hits = []
        for _tag20, _wks in (("东西缝", _lr_wrap), ("南北缝", _tb_wrap)):
            for _wk in _wks:
                _rgb = ((_wk >> 16) & 255, (_wk >> 8) & 255, _wk & 255)
                _pid = cols.get(_rgb)
                _wrap_hits.append("%s 省%s%s" % (_tag20, _pid if _pid is not None else "?", _rgb))
        if _wrap_hits:
            add(20, "FAIL", "存在跨地图接缝的包裹省",
                "共 %d 处同省同时接触对侧边缘（%s）—— 会触发 borders 构建异常与主菜单渲染崩溃（+17823347）"
                % (len(_wrap_hits), "、".join(_wrap_hits[:5])))
        else:
            add(20, "PASS", "无跨地图接缝包裹省", "东西/南北边缘均无同色省跨缝")

    fails = [i for i in items if i["level"] == "FAIL"]
    warns = [i for i in items if i["level"] == "WARN"]
    return {"ok": not fails, "items": items,
            "summary": {"fail": len(fails), "warn": len(warns),
                        "pass": len(items) - len(fails) - len(warns)}}


def format_report(r):
    lines = []
    for it in r["items"]:
        mark = {"PASS": "PASS", "WARN": "WARN", "FAIL": "FAIL"}[it["level"]]
        lines.append("[%s] %s%s" % (mark, it["title"],
                                    ("  — " + it["detail"]) if it.get("detail") else ""))
    s = r["summary"]
    lines.append("")
    lines.append("合计：FAIL %d / WARN %d / PASS %d" % (s["fail"], s["warn"], s["pass"]))
    lines.append("结论：%s" % ("可以进游戏" if r["ok"] else "会被 MAP_ERROR 拦住"))
    return "\n".join(lines)


if __name__ == "__main__":
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    d = sys.argv[1] if len(sys.argv) > 1 else "map"
    rep = diagnose(d)
    print(format_report(rep))
    sys.exit(0 if rep["ok"] else 1)
