## 雪绒的钢铁雄心编辑器 v1.28.0

> **重要更新**｜攻克自制世界进游戏崩溃，造一个新世界首次打通实机主菜单 L3

本版本彻底定位并修复「造一个新世界」自制地图进游戏崩溃的 4 类根因，原生零手改双尺寸世界首次打通《钢铁雄心 IV》1.19 实机主菜单 L3，同时完成坐标表、天气周期与 `map_diag` 20 项格式体检升级。

### 1. 攻克自制世界州号断号崩溃

- **遵守 `replace_path="history/states"`（`xuerong/model/state/create.py`）**：
  - `_used_state_ids()` 与 `_free_state_id()` 改走 `effective_layer_files("history/states", t)`，并通过 `_state_in_effective_bases()` 仅在 `_replace_owner` 生效层及以上收集内存州，`state_create()` 同步按有效层判重。
  - 修复声明 `replace_path="history/states"` 时仍扫描原版 `1..1081` 州导致新建州从 `1082` 起跳、缺失 `1..1081` 号州引发常规启动 `读取地图失败` 及 `-debug` 报 1081 条 `Missing State ID` 后崩溃于 `PHYSFS_swapULE64`（`+11816992` / `+3649600`）的 P0 根因。

### 2. 多战略区切州与跨缝包裹根治

- **按战略区分组切州与变量遮蔽修复（`xuerong/model/world/create.py`）**：
  - `world_create()` 建州前先解析 `map/strategicregions/*.txt` 构建 `prov_to_sr`，在各战略区内部独立分组切州，消除多战略区生成下跨战略区州触发的 `MAP_ERROR`。
  - 循环变量 `r = state_create(...)` 改为 `_sr`，修复遮蔽 `map_generate()` 返回值 `r` 导致 `write_map_positions()` 收到 `size=None` 的问题，并兜底回落 `(width, height)`。
- **消除跨接缝包裹省（`qa/mapgen.py`、`qa/mapgen_extra.py`、`qa/mapgen_sea.py`）**：
  - `_clean_tiny_sea()`、`balance_sizes()` 与 `absorb_tiny()` 三处邻域扫描由 `np.roll` 改为非包裹四邻域切片（`[:-1, :]` / `[1:, :]`、`[:, :-1]` / `[:, 1:]`），杜绝跨 `x=0/w-1` 或 `y=0/h-1` 接缝合并省触发 `couldn't properly built border` 与 `PHYSFS_swapULE64 (+17823347)` 崩溃。

### 3. 坐标表、天气与格式体检升级

- **坐标表原点翻转与天气补全（`qa/mapgen_write.py`、`qa/world_stubs.py`）**：
  - 新增 `_map_xy()` 按 `h - 1 - cy` 将省质心翻转至 HOI4 左下原点并钳制边界；`write_buildings()` 第 0 列改写州 ID `int(sid)`；`write_weatherpositions()` 与 `write_empty_texts()` 按战略区 ID 写出 `small`/`big`；`WEATHER_TEMPLATE` 补齐全年 12 个月 `period`（`0.0..30.0` 至 `0.11..30.11`）。
  - `world_stubs.write_all()` 在目录已有真实 `.txt` 文件时跳过冗余 `zz_editor_stub.txt`。
- **`map_diag` 向量化提速与 20 项检查（`qa/map_diag.py`、`focus_editor_index.html`）**：
  - 省色遮罩改用 24-bit LUT 向量化提速，新增 Check #17（`replace_path="history/states"` 州 ID 连续性）、Check #18（`weatherpositions.txt` 战略区 ID 与 `small`/`big`）、Check #19（州不跨战略区）、Check #20（禁止跨 `x=0/w-1` 或 `y=0/h-1` 接缝包裹省）。
  - 更新 `#mgPanel`、`#wayWorld`、`#worldGen` 状态说明并保留「生成地图 / 造一个新世界」的 `实验性` 标签（已打通主菜单 L3，开局对局体验 L4 仍在完善中）。

### 4. 真机与回归验证摘要

- **原生零手改双尺寸 HOI4 1.19 实机 L3（均直达 `MENU_OK`，`new_crashes=[]`）**：
  - `1024×512`（`n_provinces=40, seed=11`，5 州 `1..5`）：常规 `23.1s` `MENU_OK`、`-debug` `21.7s` `MENU_OK`（`MissingStateID=0`、`MAP_ERROR=0`）。
  - `2048×1024`（`n_provinces=80, seed=23`，11 州 `1..11`，2 战略区）：`qa/map_diag.py` `20 PASS / 0 WARN / 0 FAIL`；常规 `26.1s` `MENU_OK`、`-debug` `23.1s` `MENU_OK`（`MissingStateID=0`、`MAP_ERROR=0`、`border_err=0`、`bld_not_in_state=0`、`stack_too_far=0`）。
- **自动化回归与门禁**：`tests/test_submod_e2e.py` 新增 `test_30_world_create_state_id_contiguity_and_map_diag`（全量 30 项 E2E：29 通过 + 1 跳过 `test_03`）、`qa/regress_all.py` 180/180（15 mod 各 12/12）、`qa/_test_focus_all.py` 17/17、`qa/_check_world_stubs.py` 30/30、`qa/check_game_readable.py` 45/45、`tests/routes_smoke.py` 226 OK / 0 倒退、`tests/test_http_contract.py` 21 PASS 及全量静态门禁通过。
