# ExpResin 升级方案 v3.0（草案，待确认）

> 范围：`expresin-pipeline/`（FastAPI + SQLite）与 `expresin-portal/`（Vue 3）。
> 依据：`materials/guides/ExpResin-Resin-Identity-and-API-Implementation-Guide.md`（下称「指南」）
> 状态：**方案阶段，未改动任何生产代码或数据。**
> 日期：2026-11-30

---

## 0. 结论先行

1. **指南的技术判断基本成立**：编号竞争、`ON CONFLICT` 覆盖、raw/recognized 资产漂移，在我核对的代码里都能一一对上。
2. **但指南漏掉了本项目最关键的现状**：模板里**已经存在** `02_Method_Materials.resin_type`（必填、带 9 个受控别名）和 `resin_batch`（自由文本）。所以真正的问题不是「新增一张树脂表」，而是**把已经存在的两处文本真相收敛到一个稳定身份上**。这一步设计错了，后面越做越乱。
3. **建议顺序：身份层 → 完整性 → 数据块化**。数据块是更优雅的架构方向，但块契约依赖「一个实验能稳定指向它用的材料」；身份没立稳就抽块，等于把不确定的东西固化进接口。
4. **数据块不是从零新建**：`src/derive.py` 的 `DERIVERS` 字典已经是一个块注册表的雏形，`canonical.py` 内部也已经有了标定曲线实现。这个升级本质是「把隐式分派显式化 + 补齐两个真空白块」。

---

## 1. 指南 vs 仓库实际：逐条核对

| 指南的说法 | 仓库实际情况 | 结论 |
|---|---|---|
| 编号由扫描现有 ID 生成 | [store.py](expresin-pipeline/server/store.py#L401) `next_experiment_id()` 用 `MAX(id)` + 后缀自增 | ✅ 准确 |
| 检查与写入分离，存在竞争 | [app.py](expresin-pipeline/server/app.py#L1240-L1247) 先 `get_experiment` 查占用，再 [store.py](expresin-pipeline/server/store.py#L445) `ON CONFLICT(id) DO UPDATE` | ✅ 真实风险，且比指南描述的更严重：**同编号会静默覆盖别人的实验** |
| 草稿会话有 `ses_` ID、有 owner | [store.py](expresin-pipeline/server/store.py#L23-L33)，`user_id` / `status` / `experiment_id` 齐全 | ✅ 准确 |
| 确认路由在 app.py:1202 | 确实在 [app.py](expresin-pipeline/server/app.py#L1202) | ✅ 准确 |
| 部分后续操作取「最新」raw 资产 | [app.py](expresin-pipeline/server/app.py#L1249) `latest_asset(sid,"raw_file")` 无版本钉死 | ✅ 准确 |
| 「已有可配置实验模板」 | `TEMPLATES = {"expresin_template_v1": load_template()}`（[app.py](expresin-pipeline/server/app.py#L60)）**只加载 1 个表单模板**；`config/templates/*.json` 实为按 `experiment_type` 的**记录/导出模板**，不是可切换表单 | ⚠️ 表述有偏差，影响模块化设计的前提 |
| 缺少 `resin_type/resin_batch` 现状 | 模板里已有，且 `resin_type` **required=true**、`aliases` 收敛到 9 个型号（a600/a520/c104/wac/haix/sba/sac/host/hpec），[experiment_template_v1.json](expresin-pipeline/config/experiment_template_v1.json#L87-L104) | ❌ 指南完全未提及，**这是本方案的核心风险点** |
| 未提及测试基建 | 后端装了 `pytest` 但 `expresin-pipeline/` **没有 tests 目录**，只有 `scripts/smoke_*.py` 独立脚本；前端只有 `scripts/smoke_curve_data.mjs`，无 lint/test runner | ❌ 指南 Task 0~1 要求「隔离测试库 + fixture」，基建不存在 |
| 未提及仓库护栏 | 仓库根**没有 `AGENTS.md`**，只有 `.opencode/` 下的技能规范 | ⚠️ 建议补，否则后续 agent 改动没有硬约束 |

---

## 2. 核心设计问题：三个真相来源

当前「这个实验用了什么树脂」有三处可能说法：

| # | 来源 | 位置 | 特征 |
|---|---|---|---|
| A | `02_Method_Materials.resin_type` | 模板 + `form_drafts` + `processed_json.metadata` | 必填、UI 已做受控下拉、**导出模板依赖它** |
| B | `02_Method_Materials.resin_batch` | 同上 | 可选、纯自由文本、无人校验 |
| C | `resin_id`（指南要新建） | `session_resin_links` / `experiment_resin_links` | 稳定 UUID、可检索、可反查 |

**下游依赖必须保护**（这是改动边界，好消息是范围很小）：

- [template_fill.py](expresin-pipeline/src/template_fill.py#L93-L94)：从 `meta.resin_type` 取 `adsorbent`/`resin_type`
- [batch_template_v1.json](expresin-pipeline/config/templates/batch_template_v1.json#L22)、[column_template_v1.json](expresin-pipeline/config/templates/column_template_v1.json#L21)：B 区 `adsorbent` 字段 `from: meta.resin_type`
- [standard_schema.json](expresin-pipeline/config/standard_schema.json#L233)：列映射 key `resin_type`

**因此 A 不能删。** 推荐策略：

> **A/B 降级为「显示快照」，C 是「唯一身份」。**
> 选择树脂后，后端把 `resin.name` / `batch.label` 回填进 `resin_type` / `resin_batch` 草稿（`source_type=registry`）；
> 归档时 `processed.metadata.resin_type` 仍写入快照值（导出零改动），但**归属与检索一律走 `resin_id`**。
> 无链接的历史实验保持现状，UI 显示为「未登记树脂」，绝不按名字自动回填。

这样：导出/规范长表/历史数据全部不破，而「哪些实验用了同一种树脂」第一次变得可回答。

---

## 3. 分阶段计划

### Phase 0｜基线与护栏（约 0.5 天）

- 建 `expresin-pipeline/tests/`：`conftest.py` 提供临时 SQLite（`EXPRESIN_DATA_DIR` 指向 tmp）+ 最小 workbook fixture，让后续每阶段都有回归网。
- 建 `AGENTS.md`：锁定「不改实验 ID、模糊匹配不写成关联、不动 `data/expresin.db` 真实库」三条硬约束。
- 记录改动前基线：现有归档数、`next_experiment_id` 行为、导出样本。

**验收**：`pytest` 能跑通一个「空库 → 建会话 → 归档 → 读回」的冒烟用例。

### Phase 1｜树脂身份 MVP（指南 Task 1 + 3 + 4 的核心）

1. **表**：`resins` / `resin_batches` / `resin_aliases` / `session_resin_links` / `experiment_resin_links`（`specimen_id` 列预留但恒为 NULL）。沿用 `Store._migrate()` 的 `ALTER/CREATE IF NOT EXISTS` 风格，[store.py](expresin-pipeline/server/store.py#L161-L170)。
2. **匹配**：`server/resin_match.py` 一份归一化实现 + `GET /v1/resins/resolve?q=` + `GET /v1/resins/index`。
3. **API**：`POST/GET/PATCH /v1/resins`、`/batches`、`/aliases`、`GET /v1/resins/{id}/experiments`，以及 `PUT /portal/assistant/sessions/{sid}/resin-links`。全部复用现有 `auth.get_current_user` + `_owned_session`。
4. **前端**：
   - `SetupView.vue` 只有 245 行、表单在 `TemplateForm`，插入一个「树脂」combobox 成本可控。
   - `resin_type` / `resin_batch` 升级为可输入 combobox：输入即匹配，唯一批次自动填，其余交人确认；**不做只读锁定**。
   - 新增 `/resins/:id` 详情路由（[router/index.js](expresin-portal/src/router/index.js#L34-L98) 加一条）。
   - `api.js` 加 6 个方法，沿用 `req()`。
5. **种子数据**：把 9 个既有型号做成「可选预设」（含内置别名），创建时仍需用户点确认（不自动建实体）。

**验收**：输入 `A60` 能出 `A600` 候选；`A-600` 归一化后命中；同一树脂被两个实验引用后，树脂详情页能列出两个 `RES-*`；未选树脂的流程完全不变。

### Phase 2｜完整性（指南 Task 2 + 5）

- 把 `next_experiment_id` 的分配与插入合并进 `BEGIN IMMEDIATE` 事务；显式编号冲突返回 409 而非覆盖。
- 归档事务内：校验链接归属 → 写实验 → 拷链接 → 写事件 → 标记会话 confirmed；任一失败整体回滚。
- 归档记录钉死 `raw_asset_id` / `recognized_asset_id` + sha256，导出按 ID 解析，缺失时显式报错而非替换。
- 编号 ≥1000 需按数值排序（当前 `int(tail)` 已能处理，但要补测试）。

**验收**：并发归档同一编号只有一个成功；故意在写实验后注入失败，不留半条记录。

### Phase 3｜模块化数据块（见第 4 节）

---

## 3A. 树脂身份模型与实验操作流程

### 3A.1 先把目的说准：检索与关联，不是性能

你的判断是对的：核心目的是**能回答「哪些实验用了同一种树脂」**，让实验与树脂之间形成真正的关系，而不是一段文本。我上一轮把重心放在落地细节（标签、主键分离），没把这个理由讲清楚。

但「检索更快」这个说法站不住，必须修正，否则立项时会被质疑：

| 常见说法 | 成立吗 | 说明 |
|---|---|---|
| 检索更快 | ❌ | 实验量在千级，SQLite 对文本 `LIKE` 也是毫秒级。换 ID 不会显著变快 |
| 不漏 | ✅ | `A600` / `a600` / `树脂A600` / `A-600` 是同一材料，文本检索会漏；ID 归一化不会 |
| 能 JOIN | ✅ | 从树脂反查实验、从实验反查树脂，并 JOIN 出实验类型、日期、指标 |
| 能聚合 | ✅ | 「A600 的全部实验，qₑ 分布是什么」——文本做不到可靠聚合 |

**所以立项理由是「不漏 + 可 JOIN + 可聚合」，不是「更快」。** 只追求快，加索引就够了，不值得建实体。建实体的本质是：**让「同一性」由系统维护，而不是靠每个人每次输入一致。**

### 3A.2 粒度由检索问题决定：先做两层

既然目的是检索，「相同」到哪一层就该由**你实际会问的问题**决定，而不是由架构优雅程度决定。

| 你会问的问题 | 需要的最小粒度 |
|---|---|
| 哪些实验用了 A600？ | 型号 |
| A600 在不同实验类型下表现如何？ | 型号 |
| 换了批次以后性能有没有变化？ | 批次 |
| 这袋树脂开封两个月了，还可靠吗？ | 样品 |

项目现状给了明确线索：模板里有 `resin_batch` 自由文本（说明有人在记批次），但**没有任何「开封日期」概念**（说明目前没人关心开封时长）。

**判断：第一版做两层（型号 → 批次），实验挂批次。**

- 覆盖前三个问题，也就是你提的检索需求；
- 第三个问题（批次差异）是审稿人会问的，不能省；
- 第四个问题目前不是痛点，为它建第三层会让第一版变慢、概念变多。

样品层不是删除，而是**延后**：`experiment_resin_links` 预留 `specimen_id` 可空列，将来真要记开封时间再加表，链接可平滑升级。

> 我上一轮直接上三层，是过度设计。在「有没有人问开封时长」这件事上，我按科学严谨性推断，而不是按你的实际工作流判断，这是错的。

### 3A.3 两个 ID：机器锚点 + 人类可读码

| | 主键 `id` | 可读码 `code` |
|---|---|---|
| 格式 | `resin_` / `rb_` + uuid12 | `A600-2403` |
| 可变 | **永不改，永不复用** | 可改（打错字、供应商改名） |
| 可见性 | 只在数据库和 API 里 | 打印在瓶身标签上 |
| 用途 | 链接、反查、合并 | 人找东西、扫码 |

沿用仓库既有风格（[store.py](expresin-pipeline/server/store.py#L101) `usr_<uuid12>`、`ses_<uuid12>`）。

**为什么必须分离**：人一定会把批次号敲错。如果可读码就是主键，改一次，所有历史实验的关联就断了。主键稳定、标签可改，这两件事必须解耦。

### 3A.4 表结构（第一版：两张实体表 + 两张链接表）

```sql
CREATE TABLE resins (
  id TEXT PRIMARY KEY,                -- resin_<uuid12>
  owner_user_id TEXT NOT NULL,
  tenant_id TEXT NOT NULL DEFAULT 'lab_default',
  code TEXT NOT NULL,                 -- a600（对应既有 9 个别名）
  name TEXT NOT NULL,                 -- 树脂 A600
  polymer_type TEXT,                  -- 凝胶型强碱阴离子
  functional_group TEXT,              -- 季铵
  ionic_form TEXT,                    -- Cl-
  matrix TEXT,                        -- 苯乙烯-二乙烯苯
  manufacturer TEXT,
  status TEXT NOT NULL DEFAULT 'active',  -- active | merged
  merged_into TEXT,
  notes TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);

CREATE TABLE resin_batches (
  id TEXT PRIMARY KEY,                -- rb_<uuid12>
  resin_id TEXT NOT NULL,
  lot_number TEXT,                    -- 供应商批次原样，如 2403-A
  code TEXT,                          -- 可读码片段，如 2403
  produced_on TEXT, received_on TEXT, supplier TEXT,
  status TEXT NOT NULL DEFAULT 'active',  -- active | exhausted
  notes TEXT, created_at TEXT NOT NULL
);

CREATE TABLE session_resin_links (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL,
  batch_id TEXT NOT NULL,
  specimen_id TEXT,                   -- 预留，第一版恒为 NULL
  role TEXT NOT NULL DEFAULT 'primary',   -- primary | comparison
  created_by TEXT, created_at TEXT NOT NULL,
  UNIQUE(session_id, batch_id)
);

CREATE TABLE experiment_resin_links (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  experiment_id TEXT NOT NULL,
  batch_id TEXT NOT NULL,
  specimen_id TEXT,                   -- 预留
  role TEXT NOT NULL DEFAULT 'primary',
  UNIQUE(experiment_id, batch_id)
);

CREATE TABLE resin_aliases (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  resin_id TEXT NOT NULL,
  alias TEXT NOT NULL,                -- 归一化后的字符串，如 a600
  raw TEXT,                           -- 用户原始输入，如「树脂A600」
  source TEXT NOT NULL DEFAULT 'user',-- catalog | user | merge
  created_at TEXT NOT NULL,
  UNIQUE(resin_id, alias)
);
```

`role` 一开始只支持 `primary`（主研究对象）和 `comparison`（对照树脂）。不预设 `pretreatment` 等没人用的枚举。

`resin_aliases.alias` 存归一化值，`raw` 保留原写法供界面展示。`UNIQUE(resin_id, alias)` 保证同一写法规格只学一次；**不设全局唯一**——不同型号理论上可以有同名别名，那是合并问题，不是约束冲突。

**四处索引必须建**，否则「反查」和「匹配」会退化成全表扫描：

```sql
CREATE INDEX idx_batches_resin   ON resin_batches (resin_id);
CREATE INDEX idx_erlinks_exp     ON experiment_resin_links (experiment_id);
CREATE INDEX idx_erlinks_batch   ON experiment_resin_links (batch_id);
CREATE INDEX idx_aliases_lookup  ON resin_aliases (alias);
```

### 3A.5 实验员的实际操作

**第一次用一瓶新树脂（约 40 秒）**

1. 打开 `/setup`，表单顶部是「本次实验用哪种树脂？」
2. 点「+ 登记新树脂」
3. 选型号（9 个内置 + 自定义）→ 填批次号 → 填到货日期（可空）
4. 系统返回可读码 `A600-2403`，**打印标签贴到瓶上**（同一批次再开一袋时，标签不变）
5. 保存，自动选中，回到表单

**复用已有树脂（2 次点击）**

1. 点选择器 → 列出 `active` 批次，按最近使用排序
2. 选中 → 完成

**选中之后发生什么**

- `resin_type` 填入 `a600`，`resin_batch` 填入 `2403-A`，字段仍是 **combobox，可继续改**
- 改了就重新匹配；匹配结果旁边始终有「更改」
- 顶部显示徽章：`树脂 A600 · 批次 2403-A`

> 录入阶段不住宿只读。用户的主要动作是「写名字」，字段必须是可输入的；只读只出现在归档后的档案页。

**归档时**

- `experiments.meta_json` 写入快照（`resin_type=a600`、`resin_batch=2403-A`）——**导出链路零改动**
- 同时写 `experiment_resin_links`，这才是「同一树脂」的检索依据

**事后补登**

实验做完才发现没登记：允许归档（链接为空），在实验详情页点「补记树脂」。这是必须留的口子——堵死它，人就会在记录本上另写一份。

### 3A.6 必须处理的五个边界

| 场景 | 处理 |
|---|---|
| 同一型号换批次 | 新建批次，**不复用旧 ID**。旧批次标 `exhausted`，历史实验仍指向它 |
| 一批用完再开一袋 | 第一版不区分：仍挂同一批次。若将来引入样品层，再在同一批次下加样品 |
| 重复登记（两个人各建了一次 A600） | 管理员在树脂页「合并」：把 B 的批次、别名和链接迁到 A，B 标 `merged_into=A`，**不物理删除** |
| 型号不在 9 个别名内（如自定义 A700） | `resin_type` 写入显示名 `树脂 A700`，标记 `custom`。`value_labels` 没有它，UI 显示原文，可接受 |
| 临时/借用树脂来不及登记 | 允许空链接归档，标「未登记」，不自动建实体 |

**自动匹配的硬边界**：只有「归一化后精确命中别名」**且**「该型号只有 1 个 active 批次」时才自动填充，且必须可撤销。其余情况一律要人确认。判据是数据（别名表、批次行数），不是相似度分数，也不是模型判断。

**绝不做的事**：不从 `resin_type` 文本反推 `resin_id`；不把模糊命中的结果直接写成关联。

### 3A.7 分阶段落地

| 阶段 | 内容 | 验收 |
|---|---|---|
| **A** | 4 张实体/链接表 + 别名表 + 建型号/批次 API + 列表/搜索 | curl 建一批、按 `resin_type` 反查实验 |
| **B** | setup 树脂 combobox + 四级匹配联动 | 输入 `A60` 出候选；唯一批次自动填；`A-600` 能命中 |
| **C** | 归档拷贝链接 + 树脂详情页反查 | 两个实验挂同一批次，详情页列出两个 `RES-*` |
| **D** | 左侧栏「树脂库」+ 别名管理 + 标签打印 | 能把 `a 600` 并入 A600，下次直接命中 |

D 可以晚做，但**标签要尽早**：瓶上找不到 `A600-2403`，前面全是白做。

> 检验标准：一个没参与设计的新人，不看文档，5 分钟内能把一瓶新树脂登记进去，并让实验正确指向它。

---

## 4. 模块化数据块：现状映射与真实差距

### 4.1 现状已经是「半个块系统」

| Datalab 块 | 本项目已有实现 | 成熟度 |
|---|---|---|
| **Batch Block**（平衡测量/吸附指标） | [derive.py](expresin-pipeline/src/derive.py#L128) `derive_batch()`：Cₑ / 去除率 / qₑ / 平衡时间 | 🟢 已成型，缺「块级契约」 |
| **Column Block**（穿透分析） | [derive.py](expresin-pipeline/src/derive.py#L169) `derive_column()`：处理体积 / BV / Cₜ/C₀ / 穿透 / 耗尽 | 🟢 已成型 |
| **Electrochemical Block** | [derive.py](expresin-pipeline/src/derive.py#L215) `derive_electrochemical()`，5 个 `experiment_type` 共用 | 🟢 已成型（但 5 个类型塞一个函数，块粒度偏粗） |
| **Calibration Block**（标定记录与拟合） | [canonical.py](expresin-pipeline/src/canonical.py#L315) `_build_calibration()` + [compute.py](expresin-pipeline/src/compute.py#L139) `linear_fit()` | 🟡 **逻辑存在但在 canonical 内部私有**，没有独立入口/状态/评审界面 |
| **Validation Block**（模拟-实验对比） | 无，**也不该有** | ⚪ **不属于本层**：仿真与实验分属两套系统，验证在实验助手层做（见 4.4） |

分派点：[derive.py](expresin-pipeline/src/derive.py#L295) `derive_all()` 用 `DERIVERS` 字典按 `experiment_type` 查表 —— **这就是现成的注册表**，只是没有描述符。

### 4.2 建议的块契约（最小、不推翻现有）

```python
# src/blocks/base.py
@dataclass(frozen=True)
class Block:
    id: str                 # "batch" | "column" | "electrochemical" | "calibration"
    version: str            # "batch_v1"
    applies_to: tuple[str, ...]   # 兼容的 experiment_type 键
    inputs: tuple[str, ...]       # 需要的 series/meta 键
    outputs: Mapping[str, OutputSpec]  # 名称 → {unit, method, reason_policy}
    compute: Callable[[dict, dict], dict]  # 签名保持 (series, meta) -> dict
```

改造方式：把 `derive_batch` 等**原样包装**成 `Block`，`derive_all` 改为先查块再调 `compute`，输出结构完全不变。这样 `template_export` / `canonical` 零改动，风险极低，但换来：

- 每个块可单独测试、单独版本化（`DERIVE_VERSION` 已存在，可下沉为块级）；
- 前端可按块渲染结果卡（现在 `processed.derived` 是一坨字典，没有块边界）；
- 新增块（如 Calibration 独立化）不再改动分派逻辑。

### 4.3 Calibration 要慎重

**不要重写算法，先做只读包装**：`_build_calibration` 依赖 worksheet 上下文（`ws`、`l1_regions`），抽出来需要先定义「标定输入」这一中间结构。本版本只把已有拟合结果以块形式暴露，算法一行不动。

### 4.4 校验的责任边界：三层，前两层属于我们

「Validation Block」在 Datalab 里指**模拟结果与实验结果的对比**。本项目没有仿真数据入口，而且仿真与实验本来就是两套系统——**这一层不该由 ExpResin 承担**。数据最终交给实验助手调用，科学层面的验证在那一层做。

但「不做 validation」不等于「不做校验」。必须分清三层：

| 层 | 归属 | 做法 | 例子 |
|---|---|---|---|
| **结构校验** | ✅ 本层，必须有 | 入库/映射时拒绝 | 必填字段缺失、类型不符、枚举越界、[mapping.validate_mapping](expresin-pipeline/server/mapping.py#L251) |
| **计算前置条件** | ✅ 本层，必须有 | `value=None + reason`，不猜 | 缺 C₀ 算不出去除率；总浓度高于初始浓度时去除率不适用（[derive.py](expresin-pipeline/src/derive.py#L249)） |
| **科学合理性** | ❌ 实验助手层 | 由下游判定 | qₑ 是否超理论容量、质量平衡、等温线拟合优度、跨批次异常 |

第二层的现有约定要保留并沿用：

> 任何一项缺输入、单位不明、无限值时，返回 `value=None + reason`，**不猜测**。—— [derive.py](expresin-pipeline/src/derive.py#L11)

这条约定的价值在于：我们不对数据做科学判断，但**必须如实说明为什么这里没有值**。下游拿到 `None` 与 `reason` 才能判断是「实验没做」还是「做了但算不出」。

所以本项目的产出契约是：**格式合法 + 算得出就算 + 算不出说明原因**。至于这个数对不对，不是我们的职责，也不该假装是我们的职责。

**既然验证在下游做，我们就有交付义务**：必须把原始序列和派生结果一起交出去，且不丢 `reason`。否则下游只有成品的 qₑ，没有 C₀/Cₑ 与单位，就无法复算和验证。这一点会反过来约束导出设计——**不能只导结论值**。

### 4.5 借鉴 Datalab 时要划的边界

Datalab 每个块「自带持久状态」。**我们不该照搬**：本项目已经是 SQLite + `processed_json` 单点持久化，若每个块再各存一份状态，会立刻产生双写不一致。建议：

> 块是**纯函数 + 描述符**，状态仍归 `experiments.processed_json` 与（未来）`experiment_resin_links`。块只声明「我产出什么」，不拥有存储。

---

## 5. 缺少什么

### 5.1 已确认的决策（2026-11-30）

| # | 问题 | 决定 |
|---|---|---|
| D1 | 升级顺序 | **先身份层，后数据块**。Phase 3 在 Phase 1/2 验收后启动。 |
| D2 | `resin_type` / `resin_batch` 的归属 | **链接为准，文本降为只读快照**。选中树脂后由后端回填，用户不可直接编辑文本；导出与规范长表保持现状。 |
| D3 | 首期覆盖范围 | **全部 6 个 `experiment_type` 一起**（batch / column / electrochemical ×4）。 |

D2 的落地细则（避免歧义）：

- 有链接时：`resin_type` 字段渲染为只读文本 + 「更换树脂」按钮，`source_type=registry`。
- 无链接时：字段恢复为今天的行为（可编辑下拉），历史会话不受影响。
- 归档时：`processed.metadata.resin_type` 仍写入快照值，**导出链路零改动**。
- 检索与反查：只认 `resin_id`，绝不用文本匹配。
- 新会话若用户手动填了文本但没选树脂：照常允许归档，标记为「未登记树脂」，不自动创建实体。

D3 的落地细则：选择器放在 `TemplateForm` 之上的共用区域（不按类型分支）；电化学 4 个变体共用同一个树脂选择逻辑，仅记录 `experiment_type` 差异。

### 5.2 仍需你后续确认（不阻塞 Phase 0/1 开工）

1. **树脂注册表可见性**：指南假设「仅本人可见」，暂按此实现。若需要同实验室共享，属于访问模型的独立变更，需单独定。

### 5.3 实施时才能确定（需要数据/环境）

1. **真实库现状**：`expresin-pipeline/data/expresin.db` 里现有实验数量、有多少条 `resin_type` 是空/异常值 —— 迁移策略要依赖这个分布。
2. **9 个型号之外是否还有野生写法**：如果历史数据里存在 `A-600`、`a 600`、`树脂A600` 等变体，需要先定归一化规则，否则种子列表会显得「漏了很多」。
3. **是否需要 NAS/导出里体现 resin_id**：目前 `batch/column_template` 只认名称。若要写入 UUID，属于导出契约变更，需要单独决定。
4. **并发真实场景**：目前是单机 SQLite + 单进程 uvicorn。若未来多 worker，`BEGIN IMMEDIATE` 方案需要重新评估（现在够用）。

### 5.4 建议补齐的工程资产

1. `expresin-pipeline/tests/` + `conftest.py`（Phase 0 必做）
2. 根目录 `AGENTS.md`（约束 agent 不碰真实库）
3. 前端最小构建校验（`npm run build` 已可，但无 lint；不建议本期引入）

---

## 6. 建议的第一个可交付切片

> **一周内可验收的最小闭环**：登记一个树脂批次 → 在 setup 选中 → 归档两个实验 → 树脂详情页看到两个 `RES-*` → 导出模板内容与今天完全一致。

不含：样品/开封时间层级、实验后补关联 UI、并发加固、数据块重构。

理由：这条切片能同时验证「身份模型对不对」和「兼容性有没有破」，且不触碰最危险的事务改造。跑通它，Phase 2/3 才有可靠地基。

---

## 7. 界面 / Jarvis / API 改动清单

### 7.1 界面

#### 7.1.1 SetupView（核心改动）

现状：三栏 `WorkbenchLayout`（chat / form / inspector），表单用 [TemplateForm.vue](expresin-portal/src/components/TemplateForm.vue#L14) 渲染 `preSheets`。

| 改动 | 落点 | 说明 |
|---|---|---|
| 树脂选择区 | `#form` 槽，`PanelHead` 之下、`TemplateForm` 之上 | 新增 `ResinCombobox.vue` |
| 登记卡 | 选择器内弹出的 `ResinCreateSheet.vue` | 型号下拉（来自 `/v1/resin-catalog`）+ 批次号 + 到货日期 |
| 智能输入 | `TemplateForm` 新增 `suggest` 配置，把 `resin_type` / `resin_batch` 升级为 combobox | 用户直接打字，输入即匹配。**不用 `locked` 锁死**——「写名字」是主要录入方式 |
| 状态徽章 | `#actions` 槽，与草稿状态并排 | `树脂 A600 · 批次 2403-A` / `未登记树脂` |
| 校验提示 | `MetadataInspector` | 未选树脂时把 `resin_type` 的提示文案从「请填写」改为「请选择树脂」 |

#### 选择器与「写名字自动对应」

用户的主要动作是**直接写名字**，不是从下拉里翻。所以树脂录入走 combobox（可输入可下拉），匹配规则分四级：

| 输入情况 | 行为 |
|---|---|
| 精确别名命中，且该型号只有 1 个 active 批次 | **自动填充**，字段旁提示「已匹配 A600 · 2403-A，点击更改」 |
| 精确别名命中，但有多个批次 | 下拉列出批次，必须选一个 |
| 命中多个型号（如 `A60` 同时指向 A600 / A600S） | 型号也要选，不自动 |
| 模糊命中（如写 `A60`） | 提示「你是指 A600 吗？」，必须点确认 |
| 无命中 | 提示「未登记，登记为新型号？」，给登记入口 |

「自动填充」的安全边界有两条，**必须同时满足**：

1. 归一化后与某条别名**完全相等**（不是前缀、不是相似）；
2. 该型号只有 **1 个** active 批次。

任一不满足就交给人选。判据是数据（别名等值、批次行数），不是相似度分数，也不是模型判断——这样边界可测。

录入阶段的字段是可编辑的；**归档后**在档案页显示为只读快照。只读是给「历史记录」的，不是给「录入」的。

选择器行为：
- 默认只列 `active` 批次，按最近使用排序；
- 输入即搜（型号名 / 别名 / 批次号）；
- 底部固定「+ 登记新树脂」；
- 允许不选继续填表（归档不阻塞），徽章显示「未登记」。

#### 确认粒度：不做逐字段确认，做异常驱动

实验员不会逐个审 30 个字段——第三次就会全部点「接受」，退化成整表确认。业界（ELN/LIMS）因此普遍不用「逐字段 accept/reject」，而是**只让人处理异常**：

| 模式 | 做法 | 出处 |
|---|---|---|
| 阈值过滤 | 只对低置信度项要求确认 | 表单识别类产品的通用做法 |
| 关键字段 | 少数高代价字段强制确认 | 制药 LIMS 的关键数据标记 |
| 采集时确认 | 值产生的那一刻就问 | 语音/对话式录入 |
| 事后抽样 | 随机抽检，不逐条阻塞 | GxP 的 QA 审计惯例 |
| 签批 | 一人对整条记录签字负责 | ELN 电子签名 |

**ExpResin 采用三级漏斗**，常规路径零额外点击：

| 级 | 时机 | 触发条件 | 成本 |
|---|---|---|---|
| 1 | 录入时（对话） | 关键字段不确定、或与历史矛盾 | 一句追问 |
| 2 | 归档时（表单） | 置信度低于阈值 | 看一眼黄色字段 |
| 3 | 归档后（队列） | 低置信度但已归档 | 有空时批量处理，不阻塞 |

**判断粒度按「错误代价」分配，不按字段数量**：

| 错误代价 | 字段 | 策略 |
|---|---|---|
| 实验从检索中消失 | `resin_type` / `resin_batch` | 强制确认，不看置信度 |
| 数值偏差 | 投加量、浓度 | 阈值 + 事后抽样 |
| 无实质影响 | 备注、外观描述 | 不确认 |

「全部接受」必须保留：熟悉的模板不该强迫逐项看。

> 核心洞察：繁琐感来自**认知负荷**（每个数字都要判断对错），不是点击次数。所以解法是让大部分字段**不需要判断**，而不是减少点击。

> **已确认实验员是「边说边记」**：第一级（对话）承担主要确认，第二级（表单）只做兜底看板，第三级（队列）处理挂起项。见 7.2.3。

#### 7.1.2 左侧栏「树脂库」+ `/resins/:id`

左侧栏已经存在（[AppHeader.vue](expresin-portal/src/components/AppHeader.vue#L205) `.side-nav`，桌面常驻、移动端抽屉），三个分组：Jarvis / 实验流程 / 辅助资源。**入口加进 `resourceLinks` 首位**，不新增分组——侧栏高度有限，加一组会挤压实验流程的可读性。

```js
// AppHeader.vue resourceLinks 首位
{ to: '/resins', label: '树脂库', icon: 'M6 3h12v18H6zM9 7h6M9 11h6M9 15h4' },
```

| 页面 | 内容 |
|---|---|
| `/resins` | 型号卡片列表：名称、别名、批次数、实验数；搜索；「+ 新增型号」；合并入口（admin） |
| `/resins/:id` | 型号属性、**别名管理**、批次列表、关联实验表（`RES-*` / 类型 / 日期 / 主要指标） |

路由加 2 条，`VIEW_LOADERS` 同步。

**不进顶栏**：[router/index.js](expresin-portal/src/router/index.js#L143) 的 `NAV_ORDER` 控制页面过渡方向，只有 5 个主页面参与。`/resins` 不在 `NAV_ORDER` 里，会被当作最深层，从 archive 进出自带右滑——这是正确行为，不需要改 `NAV_ORDER`。左侧栏不在过渡序列内，加链接零风险。

#### 7.1.3 别名管理：解决「同种树脂不同写法」的地方

这是用户提到的核心问题，必须有一个显式的解决出口，而不是靠猜。

每个型号有一组 `aliases`（归一化后的字符串集合）：

| 来源 | 示例 |
|---|---|
| 内置预设 | `a600`、`amberlite a600` |
| 登记时手填 | `树脂A600`、`A-600` |
| **确认后自动学习** | 用户输入 `a 600` 并选中后，追加到该型号 |

页面能力：
- 看到某型号下所有已知写法；
- 手动增删别名；
- 把两个重复型号**合并**（B 的别名与批次并入 A，B 标 `merged_into`）。

**别名学习只在用户明确选中候选时发生**，模糊提示本身不写库。否则一次误点会永久污染匹配。

> 归一化规则见 7.3.2；`resolve` 与本地 typeahead 共用同一套规则，避免前后端判定不一致。

#### 7.1.4 ArchiveDetailView

页头加树脂徽章，点击跳 `/resins/:id`。这是「从实验反查到树脂」的唯一入口，不能省。

#### 7.1.5 不改的页面

`RecognizeView`（识别阶段与材料身份无关）、`ApiDocsView`（内容需同步，结构不变）、`AdminView`（第一期只加合并入口，不做独立树脂管理台）。

### 7.2 Jarvis 助手

Jarvis 是**两条独立路径**，改动点不同：

| 路径 | 实现 | 位置 |
|---|---|---|
| 文本/打字 | ChatPanel → `POST /messages` → `extract_fields` | [app.py](expresin-pipeline/server/app.py#L727) |
| 实时语音 | LiveKit Agent → `record_experiment_details` → 同一个 `/messages` | [doubao_server.py](expresin-voice/doubao_server.py#L193) |

#### 7.2.1 共同前提：先解析，再按歧义程度决定要不要打断

Jarvis 输出的是 `resin_type` / `resin_batch` 文本。有了登记库，匹配目标从无限文本变成有限集合，所以可以更主动——但「自动」的边界必须由歧义决定，而不是由模型自信度决定。

```
抽取到文本 → GET /v1/resins/resolve?q= → 按归一化+别名匹配 → 分级处理
```

| 解析结果 | 处理 |
|---|---|
| 精确别名命中 + 该型号仅 1 个 active 批次 | **自动绑定**，回一句「用 A600 批次 2403-A」即可，允许用户下一句改 |
| 精确别名命中 + 多个批次 | 必须确认：列出最多 3 个，追问用哪个 |
| 模糊命中（`A60` / `A-600`） | 必须确认：「你是指 A600 吗？」 |
| 无命中 | 建议登记，不建实体 |

「自动」只发生在**无歧义**的情况。这和「不按名字自动匹配」不矛盾：前者是唯一确定，后者是猜测。判据很硬——**批次数量 > 1 就必须问**，不需要模型判断。

用户确认后，把原始输入串追加为该型号的别名（7.1.3），下次同样的写法直接命中。

#### 7.2.2 文本路径

- `/messages` 响应增加 `resin: { status, candidates[] }`；`status` 取 `resolved | ambiguous | unknown | none`。
- `compose_reply` 增加树脂分支，回复里带上候选。
- ChatPanel 加 `#after-message` 插槽，渲染候选确认卡（点击即 `PUT /resin-links`）。

> 为什么不复用 `messages` 数组塞伪消息：会污染历史记录，而且语音和文本共用一个渲染器时无法区分。

#### 7.2.3 语音路径：确认发生在对话里

**前提确认（2026-12-01）：实验员边说边记录，不是事后补录。** 因此第一级漏斗（对话确认）是主路径，表单只做兜底看板。

**时序**

```
用户说完一整句
  → 抽取字段（/messages）
  → 句末判定：是否存在「关键字段 + 不确定」
  → 有  → 在本轮回复里追问（二选一），用户回答 → record_experiment_details 回写
  → 无  → 静默记录，不回复
```

**打断边界**：绝不在一句话中间插话，判定放在句末。实验员双手在操作，打断比问错更烦。

**追问必须二选一，不能开放式**

| 错误 | 正确 |
|---|---|
| 「你用的是哪个批次？」 | 「是 2403-A 还是 2403-B？」 |

开放式提问要求他重新回忆；二选一他能立刻判断，而且口语里的「对」「A」「是前面那个」都能被识别为选择。

**频率控制**（否则会变成噪音）

- 每轮对话最多追问 1 个字段；
- 同一字段当天问过就不再问；
- 用户说「先记着」「等会儿」→ 挂起，本次会话不再提。

**判定规则可测，不依赖模型**

- 关键字段：`resin_type` / `resin_batch`
- 不确定：模糊命中 / 多批次 / 与历史批次矛盾 / 置信度 < 0.85

**不加新工具，靠状态注入**

[portal_client.py](expresin-voice/portal_client.py#L170) 的 `state_for_model` 增加一行：

```
待确认：树脂批次，候选 2403-A（上次）/ 2403-B（本次识别）
```

模型据此在回复里自然追问，回答仍走已有的 `record_experiment_details`。这样保住了「第一期不加 function tool」的决策（7.2.4）。

**他本人也说错时**

追问救不了——他确实以为是 B。这时只能靠事后锚点：保留原始语音片段与时间戳，出问题时能回放（「我 15:20 说的是什么」）。不要为此增加拍照流程。

**表单降级为看板**

边说边记时表单实时刷新，实验员偶尔扫一眼即可；归档前只突出显示**未确认的关键字段**（红色），没有红色就可以直接归档。

**语音不做的**：语音登记新树脂、语音执行合并。这些是不可撤销的写操作，必须落在界面上点确认。

#### 7.2.4 语音绑定留到第二期

如果以后要「说一句话就绑定」，才需要新 tool：

```python
"select_resin": {
  "description": "当用户明确说用某批次树脂时调用。必须先复述批次号让用户确认。",
  "parameters": {"type": "object", "properties": {"batch_code": {"type": "string"}}, "required": ["batch_code"]}
}
```

配套 `PortalClient.link_resin()`。第一期不做，避免语音误绑定。

### 7.3 API

沿用现有分层：实体走 `/v1/`，会话走 `/portal/assistant/`。全部 `Depends(auth.get_current_user)`。

#### 7.3.1 树脂实体

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/v1/resin-catalog` | 9 个内置型号预设（前端选择器用，不硬编码） |
| GET | `/v1/resins?q=&status=` | 列表 / 搜索 |
| POST | `/v1/resins` | 建型号 |
| GET | `/v1/resins/{id}` | 详情（含批次、别名） |
| PATCH | `/v1/resins/{id}` | 改属性 |
| POST | `/v1/resins/{id}/batches` | 建批次 |
| PATCH | `/v1/resins/{id}/batches/{bid}` | 改批次（标 exhausted 等） |
| GET | `/v1/resins/{id}/experiments` | **反查：这个型号的实验** |
| GET | `/v1/resins/resolve?q=` | 文本 → 候选（Jarvis 与前端共用） |
| POST | `/v1/resins/{id}/aliases` | 追加别名（用户确认后调用） |
| DELETE | `/v1/resins/{id}/aliases/{alias}` | 删除别名 |
| POST | `/v1/resins/{id}/merge` | 合并重复（admin） |
| GET | `/v1/resins/index` | 全量索引（型号 + 批次 + 别名），供前端本地 typeahead |

`resolve` 用 `GET` 而不是 `POST`：它是幂等查询，会被 typeahead 高频调用，`GET` 才能走浏览器/代理缓存，也符合语义。

```json
// GET /v1/resins/resolve?q=A60
{
  "status": "ambiguous",          // exact | ambiguous | fuzzy | unknown
  "candidates": [
    {"resin_id": "resin_...", "batch_id": "rb_...", "label": "A600 · 2403-A", "resin_type": "a600", "score": 0.92}
  ]
}
```

`status` 与前端四级行为一一对应（7.1.1），前后端不各写一套判定。

#### 7.3.2 归一化规则

`resolve` 与前端本地 typeahead 共用同一份规则，实现放 `server/resin_match.py`，前端从 `/v1/resins/index` 拿已归一化的键，不要在前端重写。

```
normalize(s):
  1. 全角 → 半角
  2. 转小写
  3. 去掉空白、连字符、下划线、点、括号
  4. 去掉无信息前缀：树脂 / 离子交换树脂 / resin / amberlite / 罗门哈斯
  5. 返回结果

normalize("树脂 A-600")  → "a600"
normalize("Amberlite A600") → "a600"
normalize("罗门哈斯 a600") → "a600"
```

模糊兜底用 `difflib.SequenceMatcher`，阈值 0.75；低于阈值返回 `unknown`，**不猜测**。

#### 7.3.3 会话绑定

| 方法 | 路径 | 用途 |
|---|---|---|
| PUT | `/portal/assistant/sessions/{sid}/resin-links` | 幂等设置（body: `{batch_id, role}`） |
| DELETE | `/portal/assistant/sessions/{sid}/resin-links` | 解除 |
| GET | `/portal/assistant/sessions/{sid}/resin-links` | 读取（语音 `state_for_model` 用） |

`PUT` 必须校验：会话属于当前用户、`status=draft`、批次归属同一 owner、`batch_id` 存在。任一不满足返回 4xx，不静默忽略。

#### 7.3.4 既有端点的扩展

| 端点 | 扩展 |
|---|---|
| `POST /sessions/{sid}/confirm` | 事务内拷贝 `session_resin_links` → `experiment_resin_links`；响应加 `resins` |
| `GET /v1/experiments/{id}` | 响应加 `resins`（含 snapshot 与 batch 信息） |
| `GET /v1/experiments?resin_id=` | 按树脂过滤（反查的另一种入口） |
| `GET /v1/experiments/{id}/export/template` | **不改**。仍读 `meta.resin_type` 快照 |

#### 7.3.5 第一期不做

- `/v1/resins/{id}/metrics`（聚合 qₑ 等）：qₑ 还在 `processed_json` 里，SQL 聚合不了，要等指标显式化。
- 树脂权限共享：先按 owner 隔离。

### 7.4 三个关键取舍

1. **进左侧栏，不进顶栏**：`NAV_ORDER`（[router/index.js](expresin-portal/src/router/index.js#L143)）只含 5 个主页面并控制过渡方向，加一项会让全部页面横移动画错位；左侧栏不参与过渡序列，加链接零风险。
2. **语音不加工具**：能复用 `record_details` 就别扩工具面。绑定动作留给人点。
3. **`resolve` 独立成端点**：文本、语音、未来的导入脚本都会用到同一套匹配规则；如果埋在 `/messages` 里，三处会各写一份。

### 7.5 四个需要坚持的边界

1. **自动填充只在「型号唯一批次」时发生**，判据是行数，不是模型信心。
2. **别名学习只在用户明确选中后写入**，模糊提示不落库。
3. **归一化只有一份实现**（`server/resin_match.py`），前端复用其输出，不重写。
4. **归档后字段只读**，但录入阶段永远可改——只读保护的是历史，不是输入。

### 7.6 改动文件清单

| 层 | 文件 | 动作 |
|---|---|---|
| 后端 | `server/store.py` | 4 表 + 别名表 + 9 个方法 + `_migrate` |
| 后端 | `server/resin_match.py` | 新建：归一化 + 匹配（唯一实现） |
| 后端 | `server/app.py` | 13 个路由 |
| 后端 | `server/services.py` | `compose_reply` 树脂分支 |
| 后端 | `config/resin_catalog.json` | 新建：9 个型号 + 内置别名 |
| 前端 | `components/ResinCombobox.vue` | 新建：typeahead + 四级匹配 |
| 前端 | `components/ResinCreateSheet.vue` | 新建 |
| 前端 | `views/ResinListView.vue` | 新建 |
| 前端 | `views/ResinDetailView.vue` | 新建：含别名管理 |
| 前端 | `components/AppHeader.vue` | `resourceLinks` 加「树脂库」 |
| 前端 | `components/TemplateForm.vue` | 加 `suggest` 配置（不改 `disabled` 语义） |
| 前端 | `components/ChatPanel.vue` | 加 `#after-message` 插槽 |
| 前端 | `views/SetupView.vue` | 选区 + 徽章 + 联动 |
| 前端 | `views/ArchiveDetailView.vue` | 树脂徽章 |
| 前端 | `router/index.js` | 2 条路由 |
| 前端 | `data/api.js` | 12 个方法 |
| 语音 | `portal_client.py` | 1 个方法 + `state_for_model` |
| 语音 | `doubao_server.py` | 不改（第一期） |

---

## 8. 其余可提升点（Datalab 参照之外，从代码现状直接发现）

> 本地没有 Datalab 原文，本节只沿用前面确认过的两点特征——**块级独立版本**与**可追溯**——对照代码看出以下差距，其余为代码本身的问题。

### 8.1 必做：归档后的数据能被无声改写

**现状**：同一会话重复 confirm 会再次走 `create_experiment`，[store.py](expresin-pipeline/server/store.py#L445) 用 `ON CONFLICT(id) DO UPDATE` 直接覆盖；而 `build_processed` 在 confirm 时**重新计算**（[app.py](expresin-pipeline/server/app.py#L1253)）。

**注意这是有意设计**，注释写的是「幂等归档，重试不抛主键冲突」（[store.py](expresin-pipeline/server/store.py#L435-L437)）。问题不在意图，在于它把两种不同的事混成了一件：

| 场景 | 是否该覆盖 |
|---|---|
| 网络重试、重复点击 | ✅ 应该幂等 |
| 改了草稿字段后重新归档 | ❌ 这是新内容，不是重试 |
| 识别结果变了、算法升级了 | ❌ 历史被静默重写 |

**后果**：同一个 `RES-2026xxxx-xxx` 可能先后对应两套派生数字，且没有版本记录可回溯。下游拿它做对比或训练时无法判断哪版为真。

**改法**：用「输入是否变化」区分，而不是用「编号是否已存在」：
- `raw_sha256` 与 `processed_json` 的 `input_hash` 都未变 → 幂等更新，安全；
- 任一变化 → 返回 409，或走 `experiment_revisions`（append-only）显式升 `revision`；
- 归入第 3 批。

> 不同会话占用同一编号已经有 409（[app.py](expresin-pipeline/server/app.py#L1241-L1245)），但**同一会话**重新 confirm 仍是覆盖。这是缺口。

### 8.2 必做：块级版本与输入指纹

**现状**：`processed_json` 是一整坨 `{derived, recognized_data, ...}`，算法版本只有全局的 `DERIVE_VERSION` 一个字符串。

**后果**：无法回答「这个 qₑ 是哪版算法、基于哪版识别结果算出来的」。数据一旦交给下游，就失去了可复现性。

**改法**：块输出统一为
```json
{"block_id": "batch", "version": "batch_v3", "input_hash": "sha256:...", "output": {...}}
```
`input_hash` 取「原始序列 + 关键参数」的指纹；指纹变则旧值必须标 stale。

> 这比「抽注册表」更有价值。第 4 批如果只做了描述符、没做版本与指纹，收益有限。

### 8.3 应做：未知类型不再静默降级

**现状**：[derive.py](expresin-pipeline/src/derive.py#L298) `derive_all` 查不到类型时 `return {}`。

**后果**：新增一个 `experiment_type`，派生结果为空，界面显示正常，没有人知道计算没跑。

**改法**：返回 `{"status": "unsupported", "reason": "..."}`，前端显示「该类型暂无计算块」。成本极低。

### 8.4 应做：schema 版本化

**现状**：[store.py](expresin-pipeline/server/store.py#L161) `_migrate()` 靠 `PRAGMA table_info` 探测列名。

**后果**：这次要加 5 张树脂表，`_migrate` 会变成一串 `if`，且无法保证多环境迁移顺序一致。

**改法**：用 SQLite 原生 `PRAGMA user_version` + 顺序迁移函数，零依赖。归入第 0 批。

### 8.5 应做：分页

**现状**：`list_experiments(limit: int = 100)`（[app.py](expresin-pipeline/server/app.py#L1297)）只有上限。

**后果**：树脂反查上线后，查询会从「按人」变成「按型号」，返回集会变不确定。

**改法**：`(created_at, id)` 游标分页，不用 offset。

### 8.6 决策债：`tenant_id` / `project_id` 是空壳

全库硬编码 `lab_default` / `DEMO`（[store.py](expresin-pipeline/server/store.py#L25-L27)）。保留但不生效，会让后续查询和权限判断建立在错误假设上。

**改法**：一期明确「单实验室、单租户」，在 README/AGENTS 写清；要么真用，要么注释标明「未启用」。不要留着假装支持。

### 8.7 可选：保存的视图

有了 `resins` 之后，「A600 的所有柱实验」「本月未归档」这类组合查询会反复出现。可用 `saved_views {id, name, filter_json}` 存下来。

**但不急**：先把 `/v1/resins/{id}/experiments` 和 `?resin_id=` 做好，等真的有人重复筛再说。

### 8.8 明确不做

| 不做 | 理由 |
|---|---|
| 块级独立持久状态 | 双写不一致；状态归 `experiments` 一处 |
| 通用 ETL / 任意 schema 引擎 | 模板是固定的六类实验，抽象成通用引擎只增加复杂度 |
| CRDT / 多人协同编辑 | 单机实验室，冲突概率极低，成本极高 |
| 内置仿真/验证 | 已确认在实验助手层（4.4） |
| 引入 ORM / Alembic | 单机 SQLite，现有手写 SQL 足够；版本化用 `user_version` 即可 |

### 8.9 归入批次

| 项 | 批次 | 成本 |
|---|---|---|
| 归档不可变 + 修订表 | 3 | S |
| schema 版本化 | 0 | S |
| `tenant/project` 标注或清理 | 0 | S |
| 未知类型提示 | 4 | S |
| 块级版本 + 输入指纹 | 4 | M |
| 分页 | 3 | S |
| 保存的视图 | 之后 | M |

---

## 9. 从 Codex 竞品研究中学到的（2026-12-01）

来源：`ExpResin-Competitive-Research-v2.md`（研究截止 2026-11-29，代码快照 `f13e926`）。以下只保留**能改变我们做法**的部分，不复述竞品清单。

### 9.1 方法层：断言必须带证据等级

报告末尾的审计表是全文最值得学的结构。它对每个宣称做三选一处理：**保留 / 改写 / 删除**。

| 曾考虑的说法 | 审计结果 |
|---|---|
| ExpResin 有完整多租户、外部 agent、VirtualResin 验证平台 | **改写**：这些是 roadmap，不是已实现 |
| 通用 agent 不能处理表格、无法复现 | **删除**：与文档记载矛盾 |
| 只有 ExpResin 结构化原始研究数据 | **删除**：Uncountable / NOMAD / datalab / Benchling 高度重叠 |
| OpenScience 的基准领先证明它会超过 ExpResin | **删除**：设置与预算不同，未做同表对比 |
| ExpResin 已消除幻觉映射 | **改写**：历史基准记录的是失败，现状需重测 |

**要学的动作**：对外表述（导师汇报、论文、demo）前，先把每句话过一遍这三档。我们的方案文档 0–3 节已经这么做了（区分「已实现 / 模板已有 / 真空白」），这个习惯要保持。

### 9.2 分母诚实：两个准确率不能混着说

| 基准 | 结果 | 但分母是 |
|---|---|---|
| benchmark-v0 | 129/129 列映射正确 | **只含熟悉的标准表头** |
| benchmark-hallucination-v0 | 14 个无意义表头**全部**被映射，5 个置信度 ≥0.8 | 全部 14 列 |

两者合起来讲「准确率 100%」会被当场问倒。正确说法是：**在标准表头上 100%，在无意义表头上 0% 拒答**。这恰好说明「弃答（abstention）」才是我们的核心技术指标，而不是准确率。

对应到树脂匹配：四级匹配里「模糊必须确认」「无命中不猜」不是保守，是同一个能力。

### 9.3 评估设计：四个必须照做的点

1. **按 workbook / 来源切分，不按单元格切分**——否则同一张表的其他单元格泄漏进测试集。
2. **零配置 vs 配置后分开报**——Uncountable 的上传器需要先配置映射；我们的卖点正是「拿到陌生表直接跑」，混着报就看不出差异。
3. **指标要用「被接受预测的错误率」和「高置信度无依据映射率」**，而不是总准确率。后者才是幻觉的直接度量。
4. **记录 token / 时间 / 人工修正次数**——只报准确率无法回答「值不值得用」。

### 9.4 产品层：五个具体借鉴

| 来源 | 做法 | 对我们的意义 |
|---|---|---|
| Uncountable | 上传器需要配置映射 | 反面基准：**零配置**是我们的差异点，要测出来 |
| TetraScience | raw / processed 分层 + provenance/audit | 我们已有分层，但 audit 不完整（见 8.1、8.2） |
| Benchling | 多轮抽取，**文档来源与字段分离** | 对应 `field_provenance`，目前是隐式的（8 节未列，见 5 节缺口） |
| datalab | 原始文件同步、关系图、Python API、插件、可自托管 | **通用层不要自建**：先评估复用其数据模型，我们只做离子交换的领域约束 |
| AIPOCH | 便携研究包 `.science` | 对应计划中的 Evidence Package，可借用封包格式而非自创 |

### 9.5 定位：把「做了个平台」换成「验证了一个 trade-off」

报告建议的研究问题是窄且可证伪的：

> 在异构实验室表格上，科学约束下的映射管线能否在**覆盖率、语义映射准确率、弃答、可复现性**四项之间取得优于通用科学 agent 的权衡？

这比「我们做了 AI 科学家」有价值得多，因为它允许被证伪。

**定位句**（建议对外统一）：
> ExpResin 是离子交换实验的证据与验证基础设施，把异构实验记录转成**可审计、可复用**的测量数据，并暴露给本地或外部研究 agent。

关键词是「证据基础设施」，不是「AI 平台」。

### 9.6 一处与当前决策的冲突，必须解决

报告把「experiment–simulation validation」列为差异化方向之一（第 6 节第 5 行），并建议「与 VirtualResin 定义版本化的对比契约」。

但 4.4 已确认：**验证在实验助手层做，不在本层做**。

两者可以调和，但要在措辞上分清：

| 我们做 | 我们不做 |
|---|---|
| 定义对比契约（观测项、单位、假设、方法版本） | 执行仿真、跑对比、判定谁对 |
| 保证导出数据可被契约消费 | 内置仿真数据源 |

**结论**：validation 的「契约」属于我们，「执行」不属于我们。外部文档（roadmap、汇报材料）要按这个口径改，否则会与 4.4 自相矛盾。

### 9.7 立刻可做的三件事

| # | 动作 | 成本 |
|---|---|---|
| 1 | 重跑 hallucination probe，拿到当前拒答率（历史 14/14 全映射，现状未知） | 半天 |
| 2 | 把「129/129」的表述改成「标准表头 129/129；无意义表头需弃答」 | 10 分钟 |
| 3 | 检视 datalab 的数据模型，决定「复用 / 参考 / 不用」，写一句结论进文档 | 半天 |

### 9.8 不要学的部分

报告本身也提醒：竞品功能对照表是**描述性**的，`?` 表示「证据未确立」，不表示对方没有。不要把这张表当成绩效评分，也不要在没有同表对比前声称优势。

> 报告原话：*Do not assert an improvement before measuring it.*

### 9.9 短名单逐条：datalab 之外各自能学什么

标注 `[报告]` 为报告明确写的，`[判断]` 为我据此推断、需验证。

#### Uncountable — 「最接近的商业导入反例」

| 可学点 | 来源 | 落到我们哪里 |
|---|---|---|
| 它的上传器**必须先配置映射**才能导入 | [报告] | 这是我们可以被测量的差异点：同一批 workbook，配置后 vs 零配置，比错误率和人工耗时 |
| 材料 → 配方 → 工艺 → 测量 的分层 | [判断] | 我们只有 Experiment → Measurements，缺材料/批次层；resins 正是在补这一层，但可对齐它的层级命名 |
| 导入前的结构预览与差异高亮 | [判断] | `MetadataInspector` 已有映射预览，缺「与上次同表结构的差异」（哪些列新增/消失） |

**最实用的一条**：把「配置 vs 零配置」做成一个正式实验，而不是当作卖点口头宣称。

#### NOMAD — 「开源科学数据基础设施的另一种形状」

和 datalab 的区别：datalab 偏 ELN（实验记录），NOMAD 偏**计算与测量的统一归档**。

| 可学点 | 来源 | 落到我们哪里 |
|---|---|---|
| parser 是插件，产出统一 schema | [报告] | 我们的 `recognize → mapping → derive` 同形，但没有入口契约；新类型要改 `derive.py`（8.3） |
| entry 归档后再改要产生新 version | [判断] | 直接支持 8.1 的「归档不可变 + revisions」 |
| quantities（原始）与 results（派生）明确分离 | [判断] | 我们已有 `recognized_data` / `derived`，但界面与导出里混在一起 |

#### Claude Science — 「通用 agent 体验的基准」

它最重要的不是功能，而是**确认粒度**。

| 可学点 | 来源 | 落到我们哪里 |
|---|---|---|
| 对 agent 产出的每个对象逐项 accept / reject | [判断] | 我们现在归档是**整表 confirm**（`confirmSession()` 不传 `fields`，[api.js](expresin-portal/src/data/api.js#L204)）。但后端 `ConfirmIn.fields` + `log_confirmation` **已支持字段级**（[app.py](expresin-pipeline/server/app.py#L1209-L1223)），识别阶段也已有**列级** `ColumnReviewIn`。缺的是归档前的字段级交互 |
| 作为对照组跑同一批 workbook | [报告] | 评估设计里必须有通用 agent 基线，否则「优于通用 agent」无法成立 |

**这是本轮最具体的一个 UI 改进**：字段级确认。通道已经存在，缺的是把它接上。

> 准确表述：不是「日志里已有历史」，而是「**接口支持字段级，前端没调用**」。主流程不写 `confirmation_log`，这也是审计链缺失的原因（见 8.1）。

#### AIPOCH Open-Science — 「便携证据包」

| 可学点 | 来源 | 落到我们哪里 |
|---|---|---|
| `.science` 封包：代码 + 数据 + 环境 + 产物 + manifest | [报告] | 我们的 Evidence Package 直接对齐这个结构，不自创 |
| manifest 记录输入哈希、版本、环境 | [报告] | 与 8.2 的 `input_hash` 同源，但它在**封包层**做，不只 DB 层 |
| 包能在不装原系统的情况下被验证 | [判断] | 我们现在导出 Excel，脱离系统就断了追溯链。这是真实差距 |

#### Synthetic Sciences OpenScience — 「本地可重复编排」

| 可学点 | 来源 | 落到我们哪里 |
|---|---|---|
| 本地运行、可重复、开源 | [报告] | 与「单机优先」定位一致，可用来论证单机不是缺陷 |
| agent 任务编排方式 | [判断] | 优先级低：我们不做通用编排，只做单条实验流程 |

**结论**：这一条只学定位话术，不学实现。

#### 小结：datalab 之外，按性价比排序

| 排 | 可学点 | 成本 | 归属 |
|---|---|---|---|
| 1 | 字段级 accept/reject（Claude Science） | S | 独立小改，可立刻做 |
| 2 | 归档版本化（NOMAD 佐证） | S | 第 3 批（8.1） |
| 3 | 封包 manifest（AIPOCH） | M | 之后 |
| 4 | 配置 vs 零配置对照实验（Uncountable） | M | 第 4 批之后的评估 |
| 5 | 本地优先话术（Synthetic Sciences） | XS | 文档 |

### 9.10 VirtualResin 是同组项目，不是外部产品

**结论**：契约可以直接谈，不需要等外部对接方。

但正因为是同组，反而更容易犯两个错：

| 风险 | 后果 |
|---|---|
| 把导出格式直接绑死他的内部模型 | 他改一次模型，我们的导出就破一次 |
| 用「替他跑对比」来证明我们的价值 | 又回到 4.4 已经排除的范围 |

**建议做法**：

1. **契约文档**：`docs/contracts/virtualresin-comparison.md`，只写三样——观测项、单位、版本号。不写他的模型内部结构。
2. **共享 fixture**：挑一组真实实验（同一树脂、同一批次、有完整 C₀/Cₑ/体积/质量），双方各写一份期望输出。这是最低成本的协作起点，比先谈接口格式有效。
3. **我们只承诺**：给定 `experiment_id` 与版本，能取到可复算的原始序列 + 派生值 + `reason`。他承诺什么，由他写。

**不要做的事**：在 ExpResin 里内置「对比结果表」。那是他的输出，不是我们的数据。

### 9.11 「配置 vs 零配置」对照实验（具体设计）

#### 这句话的意思

Uncountable 这类商业 LIMS 导入 Excel 前，必须先做**一次映射配置**：告诉系统「第 3 行是表头，A 列是时间，B 列是浓度」。配置一次，同类表以后都能用。

ExpResin 走的是**零配置**：拿到表直接跑，自动找表头、自动判断列语义。

「把卖点变成实验」＝ 不要声称零配置更好，而是**测出来它在什么条件下更好**。

#### 为什么必须测

汇报时一定会被问：

> 「你们零配置准确率 92%？那让人先配置一下，是不是就 98% 了？」

没有对照数据，这个问题答不了，整个卖点就变成话术。

#### 怎么测

| 步 | 动作 |
|---|---|
| 1 | 选 10–20 份真实 workbook（不同人、不同时期、不同仪器导出） |
| 2 | 人工标注 ground truth：每份表里「哪一列是什么字段」 |
| 3 | **A 组（零配置）**：直接跑，记录识别结果、拒答项、修正次数、耗时 |
| 4 | **B 组（配置）**：先由人写出列映射规则（模拟 LIMS 的配置步骤），记录配置耗时，再跑 |
| 5 | 比对四类指标，不需要统计显著性（样本太小） |

#### 指标

| 指标 | 为什么重要 |
|---|---|
| 列映射准确率 | 传统指标 |
| **端到端耗时**（配置 + 运行） | 配置模式的主要成本在这里 |
| **人工修正次数** | 比准确率更贴近实际体验 |
| 首次可用时间 | 新格式表从上传到出结果 |

#### 预期结论长什么样

大概率是：

> 配置后准确率 96%，但每份新表需 20–30 分钟配置；零配置 88%，0 分钟。在「表格式每周都变」的场景下，零配置的期望总代价更低。

**这个表述比「我们准确率 92%」强得多**，因为它回答了「什么时候不适用」。

#### 最小可行版本

不需要真的用 Uncountable（拿不到）。B 组可以退化为：

- **人工配置基线**：一个人看表、写列映射 JSON，记录耗时；
- 或 **通用 agent 基线**：把同样的表交给通用模型，记录结果与耗时。

10 份表、两个人各跑一遍，两天能出结果。
