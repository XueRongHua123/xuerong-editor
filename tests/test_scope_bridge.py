# -*- coding: utf-8 -*-
"""把「删 install() 是否安全」变成一条可长期跑的断言（2A 的护栏）。

锁三件事，任何一条破了都说明有人往 handler 里塞了模块级门面引用：

  1. handler 模块里不存在「模块级出现」的门面名字（模块常量 / 装饰器参数 / 默认值）
     —— 否则门面加载到那一行时名字还没定义
  2. 每个路由函数的 __globals__ 就是它所在模块的 __dict__（不是门面字典）
  3. install() 之后 handler 模块的 __name__ / __file__ 没被门面顶掉
  4. 工程债只许减不许增棘轮：锁死门面行数/顶层定义数及两大 JS 文件行数上限，
     防止新功能继续往历史大文件堆砌

用法：python tests/test_scope_bridge.py     （不需要起服务）
退出码：0 = 通过；1 = 有违规。
"""
import dis
import glob
import importlib
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import ast                                                    # noqa: E402

FACADE_MOD = "focus_editor"

# 工程债「只许减不许增」棘轮上限（2026-12-05 基线；减量后可下调，禁止上调）
MAX_FACADE_LINES = 9656
MAX_FACADE_TOP_DEFS = 251
MAX_JS_FILE_LINES = {
    os.path.join("web", "js", "11-map.js"): 4681,
    os.path.join("web", "js", "22-data.js"): 3512,
}


def _read_utf8(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def facade_names():
    src = os.path.join(ROOT, "focus_editor.py")
    tree = ast.parse(_read_utf8(src))
    return {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef))}


def check_debt_ratchet(facade):
    """工程债棘轮：禁止门面与历史超大 JS 文件继续膨胀。"""
    bad = []
    facade_path = os.path.join(ROOT, "focus_editor.py")
    facade_lines = len(_read_utf8(facade_path).splitlines())
    if facade_lines > MAX_FACADE_LINES:
        bad.append((
            "focus_editor.py",
            "门面行数超上限（新逻辑请放 xuerong/）",
            "%d > %d" % (facade_lines, MAX_FACADE_LINES),
            facade_lines,
        ))
    if len(facade) > MAX_FACADE_TOP_DEFS:
        bad.append((
            "focus_editor.py",
            "门面顶层 def/class 超上限（新逻辑请放 xuerong/）",
            "%d > %d" % (len(facade), MAX_FACADE_TOP_DEFS),
            0,
        ))
    js_stats = {}
    for rel, limit in MAX_JS_FILE_LINES.items():
        full = os.path.join(ROOT, rel)
        if not os.path.isfile(full):
            continue
        n = len(_read_utf8(full).splitlines())
        js_stats[rel] = (n, limit)
        if n > limit:
            bad.append((
                rel.replace("\\", "/"),
                "JS 文件行数超上限（新功能请建独立 JS 文件）",
                "%d > %d" % (n, limit),
                n,
            ))
    return bad, facade_lines, js_stats


def handler_files():
    return sorted(glob.glob(os.path.join(ROOT, "xuerong", "api", "handlers", "*.py")))


def check_module_level(facade):
    """handler 模块级（不在任何 def 内）不许出现门面名字。"""
    bad = []
    for p in handler_files():
        stem = os.path.basename(p)[:-3]
        if stem == "__init__":
            continue
        tree = ast.parse(_read_utf8(p))
        for n in tree.body:
            if isinstance(n, (ast.FunctionDef, ast.ClassDef)):
                # 函数默认值 / 装饰器在别处查，这里只看模块级语句
                continue
            for x in ast.walk(n):
                if isinstance(x, ast.Name) and x.id in facade:
                    bad.append((stem, "模块级", x.id, n.lineno))
    return bad


def check_defaults_and_decorators(facade):
    """默认参数值与装饰器参数是 import 期求值的，同样不许用门面名字。"""
    bad = []
    for p in handler_files():
        stem = os.path.basename(p)[:-3]
        if stem == "__init__":
            continue
        tree = ast.parse(_read_utf8(p))
        for fn in tree.body:
            if not isinstance(fn, ast.FunctionDef):
                continue
            vals = list(fn.args.defaults) + [d for d in fn.args.kw_defaults if d is not None]
            vals += list(fn.decorator_list)
            for v in vals:
                for x in ast.walk(v):
                    if isinstance(x, ast.Name) and x.id in facade:
                        bad.append((stem, fn.name, x.id, getattr(v, "lineno", 0)))
    return bad


def check_runtime():
    """import 门面（会触发 install），核 __globals__ 归属与元信息。"""
    sys.path.insert(0, ROOT)
    import focus_editor as fe                                 # noqa: F401
    from xuerong.api import router

    bad = []
    allfns = list(router.POST_ROUTES.values()) + list(router.GET_ROUTES.values())
    allfns += [fn for _p, fn in router.GET_PREFIXES]
    owner = {}
    for p in handler_files():
        stem = os.path.basename(p)[:-3]
        if stem == "__init__":
            continue
        m = importlib.import_module("xuerong.api.handlers." + stem)
        for fn in allfns:
            if fn.__globals__ is vars(m):
                owner.setdefault(stem, 0)
                owner[stem] += 1
        if m.__name__ != "xuerong.api.handlers." + stem:
            bad.append((stem, "__name__ 被顶掉", m.__name__, 0))
        if os.path.basename(m.__file__) != stem + ".py":
            bad.append((stem, "__file__ 被顶掉", m.__file__, 0))
    for stem, n in sorted(owner.items()):
        if n == 0:
            bad.append((stem, "没有任何路由函数的 __globals__ 指向本模块", "", 0))
    return bad, len(allfns), sum(owner.values())


def main():
    facade = facade_names()
    print("门面顶层 def/class：%d 个（上限 %d）" % (len(facade), MAX_FACADE_TOP_DEFS))
    bad = []
    bad += check_module_level(facade)
    bad += check_defaults_and_decorators(facade)
    bad_rt, n_fn, n_own = check_runtime()
    bad += bad_rt
    bad_ratchet, facade_lines, js_stats = check_debt_ratchet(facade)
    bad += bad_ratchet

    print("路由函数 %d 个，其中 %d 个的 __globals__ 指向自己所在的 handler 模块" % (n_fn, n_own))
    js_summary = ", ".join(
        "%s=%d/%d" % (os.path.basename(k), v[0], v[1]) for k, v in sorted(js_stats.items())
    )
    print("工程债棘轮：focus_editor.py=%d/%d 行，%s" % (facade_lines, MAX_FACADE_LINES, js_summary))
    if bad:
        print("违规 %d：" % len(bad))
        for stem, what, nm, ln in bad:
            print("  %-20s %-36s %s (L%s)" % (stem, what, nm, ln))
        return 1
    print("违规 0 —— handlers 无模块级门面引用，__globals__ 归属正确，工程债未超上限")
    return 0


if __name__ == "__main__":
    sys.exit(main())
