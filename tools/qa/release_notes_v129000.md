## 雪绒的钢铁雄心编辑器 v1.29.0

> **重要更新**｜新增父 mod 更新跟随与三方合并工作台，父 mod 升级后可自动合并与裁决冲突

本版本为 Submod 工作台上线完整的「父 mod 更新跟随」能力，涵盖写时接管基线账本、纯 Python 行级三方合并与双主题冲突裁决面板，同时修复双可写层加载时事件与国家精神写穿父 mod 的缺陷。

### 1. 写时接管（COW）基线账本（`xuerong/core/adopt_base.py`）

- **接管即落盘原始父层基线**：接通全仓 9 处 COW 接管落点（通用 `ensure_writable_file`、事件、国家精神、科技、科技树 GUI、州存档、装备枚举与单文件/目录批量接管），在顶层 submod 下维护 `.xuerong/adopt_base/manifest.json`（无 BOM 原子索引，不写入本机绝对路径）与内容寻址去重快照 `blobs/`。
- **二次编辑不覆盖基线与大文件保护**：同一文件（大小写不敏感）后续保存默认保留首次接管时的父层 `base` 哈希与快照；单文件超过 4 MB 时只记录 `base_sha256` 与 `size`，不重复拷贝大体积二进制文件。
- **发布打包零泄漏**：`xuerong/model/mod_publish.py` 在打包过滤名单纳入 `.xuerong`，工坊导出目录与 `.zip` 发行包中不会混入编辑器基线元数据。

### 2. 上游更新检测与纯 Python 行级三方合并引擎（`xuerong/model/upstream_sync.py`）

- **六类状态自动判定与三条 HTTP 接口**：新增 `GET /api/upstream_sync`、`GET /api/upstream_sync/detail`、`POST /api/upstream_sync/apply`；同时扫描基线账本登记文件与历史手工覆写重合文件，按严重程度排序输出 `conflict`、`auto_mergeable`、`parent_only`、`parent_removed`、`no_base`、`clean`。
- **行级三方合并与对象摘要**：基于 `difflib.SequenceMatcher(autojunk=False)` 实现 base-anchored 行级三方合并，区分单方改动、双方同改收敛、无重叠自动合并与冲突块标记；详情视图同步输出三组 unified diff 与国策 / 事件 / 国家精神的对象 ID 增删改摘要（大文件与二进制文件自动安全降级）。
- **写盘安全护栏**：支持 `apply_merge`、`take_parent`、`keep_mine`、`mark_baseline`；写盘前强制拦截未解决冲突标记（`MERGE_CONFLICT`）与 `.txt/.gui/.gfx` 花括号不配平（`BRACE_UNBALANCED`），严格遵守仅 `.yml` 写入 UTF-8 BOM 规范，并先执行文件级备份与撤销快照。

### 3. 父 mod 更新检查与三方合并面板（`web/js/23-upstream-sync.js`）

- **侧栏入口与计数徽标**：侧栏新增「🔄 父 mod 更新检查」按钮与 `#upstreamSyncBadge` 实时计数徽标（存在待处理文件时自动高亮，出现冲突时标红），每次加载模组数据时自动异步刷新。
- **四组对比与快捷裁决闭环**：支持按状态、目录与关键字过滤；右侧可切换「父层变更 (BASE→PARENT)」「我的改动 (BASE→MINE)」「三方合并 / 冲突解决」「直接对比 (MINE→PARENT)」，提供一键「全部取我的 (MINE)」「全部取父层 (PARENT)」裁决、手工等宽编辑区、国策/事件/精神对象变更芯片与编辑域直跳按钮，完整适配雪夜暗色与纸页浅色双主题。

### 4. 双可写层写穿修复与跨大 mod 验收结果

- **修复事件 / 国家精神写穿父 mod**：在 `xuerong/core/paths.py` 新增 `has_covering_writable_submod()`，并在事件与国家精神保存/删除路径补齐双可写层拦截与只读保护，消除父 mod 与子 submod 同为可写且同时加载时误改父 mod 的问题。
- **HOI4 1.19 实机主菜单 L3 差分（隔离模拟父层升级）**：
  - 原版（Vanilla）：基线 `MENU_OK` `65.1s` `62` 行 → 合并后 `32.2s` `62` 行（新增 `0` 条，`PASS`）。
  - Kaiserreich（`1521695605`）：基线 `MENU_OK` `60.9s` `223` 行 → 合并后 `36.6s` `223` 行（新增 `0` 条，`PASS`）。
  - Millennium Dawn（`3374271790`）：`--post-ready-wait 12` 复测基线 `MENU_OK` `190.0s` `154` 行 → 合并后 `323.3s` `154` 行（新增 `0` 条，`PASS`）。
  - 注：本次跨 mod 验证基于隔离复制的父 mod 副本执行模拟上游版本升级，实际自用 submod 真实上游升级场景留待下次父 mod 发版时日常复验。
- **自动化回归与工程护栏**：`tests/test_submod_e2e.py` 全量 `34 tests` 在 `262.507s` 内全绿通过（0 跳过）；`qa/verify.py --quick` `11/11 PASS`；先前 `qa/verify.py --full` 其余 17 项全部通过（`qa/regress_all.py` `180/180`、`qa/check_game_readable.py` `45/45`、`tests/routes_smoke.py` `229` 条路由 0 倒退、`focus_editor.py` 与大 JS 文件均守住棘轮上限未膨胀）。
