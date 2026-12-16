---
name: ashare-mainline-analysis
description: 执行 A 股主线雷达的完整分析流程，包括取数打分、叙事评分、闸门与阶段判定、生成报告并同步到 /mainline 页面。当用户要求执行或更新主线分析、跑主线报告时使用。不用于普通行情问答。
---

# A股主线分析（主线雷达 v1.6）

## 资产位置

- 脚本包 `tools/ashare-mainline/`（Python 3.13 + requests，无第三方依赖）
- 输出契约 `tools/ashare-mainline/schema/ashare-mainline.schema.json`（枚举的唯一真源）
- 分析规则 `tools/ashare-mainline/prompt/ashare-mainline-prompt.md`（§6 叙事分、§9.2 枚举表、§15 自动化）
- 关键词映射 `tools/ashare-mainline/pipeline/news_keywords.json`（板块名 → 检索词，`news` 自动展开）
- 枚举同步工具 `pipeline/fields_doc.py`（`--write` / `--check`，把 schema 枚举注入本文与 prompt）
- 结论置信度 `pipeline/confidence.py`（四项加权现算，`--all` 可回填历史对比；build_v16 不再手填，改权重须升版本号）
- 页面入口 `src/pages/mainline/MainlinePage.vue`，实际渲染 `public/radar/index.html`（iframe）
- 空白模板 `tools/ashare-mainline/index.html`；发布用 `report-<date>.html` 覆盖 `public/radar/index.html`

## 仓库定位（可移植）

这个技能目录可以整体复制到任意 Agent 的 skills 目录，不绑定某个产品的安装路径。执行前先确定仓库根 `<REPO>`：

1. 环境变量 `ASHARE_MAINLINE_REPO` 优先；
2. 否则当前目录若包含 `tools/ashare-mainline/pipeline/daily.py`，当前目录即 `<REPO>`；
3. 否则向父目录逐级查找该文件；
4. 都找不到就向用户确认仓库路径，不要猜。

下文所有 `tools/ashare-mainline` 均相对 `<REPO>`。

## 前置检查

1. `python -m pip show requests`，确认 Python 3.13 与 requests 已装。
2. 确认 `tools/ashare-mainline/pipeline/cache/` 有最近交易日的 `panel-*.pkl`。首次使用或换机器时，从源项目复制 `pipeline/cache`（排除 `*.bak`），避免重拉 260 日 K 线。
3. 若需浏览器验证，打开 `http://localhost:8080/mainline`（`vite.config.ts` 的 `server.port` 是 **8080**）。**不要用 5173**：本机 5173 被另一个项目占用，`curl` 也返回 200，极易误判成「页面正常但内容没更新」。`127.0.0.1:8080` 可能因本机只监听 IPv6 而 502，用 `localhost` 或 `[::1]`。

## 执行流程

以下命令都在 `<REPO>/tools/ashare-mainline/` 下执行；`<as_of>` 为目标交易日 `YYYY-MM-DD`，必须是最近有数据的交易日。

### 1. 取数与打分

```powershell
python -m pipeline.daily --until score --as-of <as_of>
python -m pipeline.breadth --as-of <as_of> --verify
python -m pipeline.news --list-boards                      # 首次：看关键词映射覆盖了哪些板块
python -m pipeline.news <前一交易日> 影视院线 数字媒体      # 传板块名，自动展开关键词组
python -m pipeline.news <前一交易日> 电影票房 --max 12      # 传原始关键词（向后兼容），单点深挖
```

`--until score` 依次产出 `panel` / `run` / `limit` / `indices` / `factors` / `score` 缓存。`breadth` 是全市场涨跌家数备用通道（新浪全 A 快照）。

`news` 的板块名走 `pipeline/news_keywords.json` 映射（行业词 + 产品词 + 龙头公司各 1~2 个），
一次展开 4 个关键词，避免「关键词选偏 → 窗口内无 → 误判该板块没有催化」。多板块一起跑时末尾会打汇总，
**命中 0 条的板块会被点名**，此时先换词再判断，不要直接写「无催化」。板块不在映射表里会打 `[unmapped]`
并回退为板块名本身——遇到就顺手补进 JSON。

### 2. 写叙事分

读 `pipeline/cache/run-<as_of>.json` 的闸门矩阵与 `extra-<as_of>.json` 的 P2，按 §6 给每条候选打分，写入 `pipeline/templates/narrative.json` 的当天节点：

- 证据条数基础分 0 / 40 / 60 / 75 / 85；来源加分只取最高一条（官方原文 +15、公司公告 +10、主流媒体 +5、卖方研报 0、社媒 −10）；`min(100, 基础分+加分)`。
- 新增主线的 `CONTENT.drivers` 必须与这个分档一致，`build_v16` 会断言，不一致直接报错。

### 3. 重跑 score（必须）

```powershell
python -m pipeline.score --as-of <as_of>
```

score 缓存会把 narrative 固定下来；若先打分后写叙事，必须重跑，否则 `build_v16` 的“重算分数 vs 缓存分数”断言失败。

### 4. 补算近失板块 P2

```powershell
python -c "from pipeline.daily import auto_boards; print(auto_boards('<as_of>', 20))"
python -m pipeline.extra --as-of <as_of> --boards "<逗号分隔板块名>"
```

`build_v16` 依赖 `extra-<as_of>.json`。至少覆盖 `auto_boards` 返回的板块；只跑闸门候选会缺少 P2 覆盖说明。
`--max-boards` 默认 20，与 `auto_boards(..., 20)` 对齐。**不要把上限调小**：被截断的板块会连 P2 都不算，
闸门无从判定，等于「无法判定」而不是「淘汰」，两者性质完全不同。
若 `daily` 已经跑完才发现有板块落在窗口外，用 `extra --boards` 单独补，它会与已有缓存**合并**而不是覆盖。

### 4.5 P2 的口径边界（**不要做全样本补算**）

P2 只对两类板块计算，这已经够了：`run` 里对「P1 或 P3 已通过」的 8 个候选算，`extra` 里对近失板块按需补。

**不要再跑 `pipeline.p2full`（2026-12-10 已删除该模块）。** 理由是可证的上界，不是省事：

- 一条板块要凑够两条闸门，**必须先有 P1 或 P3**；
- `run` 第 [3] 步已经对全部 128 个板块穷举 P1/P3，只有 8 个能过其一；
- 其余 120 个 P1、P3 双双为假 → 闸门数上限就是 1 条，**P2 算不算都改变不了「过两条闸门的板块有几个」**。

那一版补算实测跑 40 分钟（5659 只成分股 × 21 根日线，westock CLI 每次调用固定开销 1.3~4.6 秒、批量硬上限 20 只），
写完 128 个板块后多闸门板块**一条未变**。所以 `coverage_detail` 的「全部板块 P2 覆盖」直接记 `full`，
`data_quality.missing` 里不再有该条；正文写「其余 N 个板块闸门上限 1 条，不影响多闸门结论」即可，
**不要**再写成「P2 未覆盖的欠账」。

顺带记住 westock CLI 的两个坑（以后任何调用都适用）：批量超 20 只**不报错、直接返回空表**（`rc=0`）；
失败是瞬时的，重试要**保持批量**（同批量再来一次能救回 84%），缩到 1 只/批会让每只成本从 0.11 秒涨到 4.1 秒。

### 4.6 指数 PE 近 52 周分位（iFinD，**必须由 agent 取数**）

`coverage_detail` 里原有一条长期 missing（旧名「板块 PE 250 日分位」，实为指数，名称与落点错配）。
现由 `pipeline/index_pe.py` 承接，但**取数环节 pipeline 自己做不到**：

iFinD 是 WorkBuddy 托管 MCP connector，凭据是加密的 Authorization header，本地 Python 无法直连、也不应去解。
所以这一步分两段——agent 取数落盘，pipeline 只做本地转正。

**① agent 取数**（6 个指数一次问完，`market` 传 `指数`）：

```
get_security_indicators(market="指数",
  query="上证指数(000001.SH)、深证成指(399001.SZ)、创业板指(399006.SZ)、科创50(000688.SH)、
         中证全指(000985.CSI)、中证红利(000922.CSI) 最新市盈率PE(TTM)及市盈率PE(TTM)分位数（52周）")
```

返回两张表：`市盈率（PE，TTM）分位数` 是 **0~100 百分数**（如 `22.6537`），`市盈率（PE，TTM）` 是 PE 值。
把它落成原始快照——**只落原始事实，不做换算**：

```python
from pipeline import index_pe
index_pe.save_raw("<as_of>", [
    {"code": "000001.SH", "name": "上证指数", "pe": 16.0265, "pct_pct": 22.6537},
    # …六个都要有，缺一个 ingest 会直接报错
], params=返回里的 indicators_params)
```

**② 转正**（纯本地，`daily` 会自动做，也可单独跑）：

```powershell
python -m pipeline.index_pe <as_of>
```

它校验「六个指数一个不缺」→ 把 0~100 转成 0~1 → 写 `indexpe-<as_of>.json`（规则号 `ifindpe-v1`）。
`build_v16` 自动读取填 `market_regime.indices[].pe_pct_250`，并把 coverage 那条记 `full`、从 `missing` 里删掉。

**口径纪律（不可省）**：

- 服务端窗口是「截止日 **52 周前** → 最新」，约 **243~245 个交易日**，与 250 交易日差 2~3%。
  字段名 `pe_pct_250` 只为兼容骨架，**一切表述写「近 52 周分位」，禁止写成「250 日分位」**。
- 只描述估值位置：**不进打分、不进 P1/P2/P3 闸门、不参与 R1/R2 惩罚**。
- 取不到时 `daily` 会沿用 3 个交易日内缓存（记 `degraded`），再没有就记 `missing`。
  **不要手工填数、不要外推**——估值分位是结论性字段，编一个数比缺一格更难被发现。
- 板块级（128 个）估值分位不在必需输入清单内：补它要先建申万↔东财映射，属维度扩容而非当期欠账。

### 4.7 涨跌家数：双源全样本核对（`build_v16` 自动做，无需单独跑）

这条欠账原先记作「全市场涨跌家数（**交易所官方口径**）」，但**该口径不存在**：
上交所只统计沪市、深交所只统计深市、北交所只统计北交所，没有「全 A 官方合计」。
要「官方」只能三家分取再相加，那仍是本地加工。所以改判为「缺第二源全样本核对」。

现行机制（`pipeline/westock.py::breadth_diff`，`build_v16` 调用）：

- 主口径不变：新浪全 A 快照 → `breadth` 本地统计（`up` / `down` / `flat` / `valid`）。
- 比对源：westock `market-overview --type updown` 的 `A股上涨股票数` 等字段。
  **这些字段本来就在 `ws-updown-<as_of>.json` 里**（`market_updown()` 存了整个 `indicators`），
  原先只解析新高/新低，其余闲置——补核对不需要新增取数。
- 阈值：上涨家数差 ≤20 只且样本总数差 ≤1% → `full`；否则 `degraded` 并提示人工复核；
  取不到 updown → `degraded`（只有字段级抽检），`missing` 里保留一条说明未核对全集。

**两层校验别混**：`breadth.verify_against_tencent()` 是抽样逐只比现价/涨幅/成交额，验的是「抓数对不对」；
`breadth_diff()` 比的是聚合结果，验的是「5500 只汇总成家数对不对」。不可互相替代，更不得拿抽样冒称全样本。

2026-12-09 实测（三日，全部通过）：

| 日期 | 本地上涨 | westock 上涨 | 差 | 总数差 | 占比差 |
|---|---|---|---|---|---|
| 12-04 | 460 | 460 | 0 | −0.09% | +0.01pct |
| 12-08 | 5234 | 5235 | −1 | −0.09% | +0.06pct |
| 12-09 | 1024 | 1024 | 0 | −0.07% | +0.01pct |

总数稳定少 4~5 只，差异来自新股/停牌/退市的收录处理。`--date` 支持回溯，需要时可扩多日。

**表述纪律**：任何地方不得出现「交易所官方口径」；通过核对后写「与 westock 全 A 口径全样本比对一致」，
并同时给出两源数字与差值，不得只写「已核对」。

### 5. 写文字

**先改 `pipeline/content.py`，再回头看 `build_v16.py` 里剩下的动态段落。**

**A. `pipeline/content.py`（按天重写的文案都在这里，改完同步 `CONTENT_AS_OF`）**

1. `CONTENT` 为每条入榜主线加内容块，字段齐全：`id / name / theme_type / aliases / stage_label / stage_confidence / rank_change / logic / catalyst / sustainability / bear_case / drivers / leader_note / ladder_note / invalidation / watch / related`。`drivers` 必须是对象数组（`type/title/detail/date/source/verified`）。
2. 全局段落：`REGIME_NARRATIVE`、`VERDICT_HEADLINE_MULTI_TPL` / `VERDICT_THESIS_MULTI_TPL`（含 `HEADLINE_REQUIRED` / `THESIS_REQUIRED` 占位符集合）、`VERDICT_POINTS`、`RISKS`、`SCENARIOS`、`PLAYBOOK`。
3. 骨架里的「一句话」字段已全部收敛到本文件末尾：`META_TAGS`、`REGIME_LABEL`、`STANCE_LABEL`、`REVIEW_TRIGGER`、`TIMELINE`。这五项原来散在 `build_v16.py` 的 1243 行里，11-10 那轮就漏了 `stance_label` 与 `review_trigger`。

**B. `pipeline/build_v16.py`（只剩数据注记与动态段落）**

`data_quality.sources[].note`、`data_quality.notes`、`window.rules`、`rotation.narrative` 里的事实句。
`rotation.narrative` 已经部分动态化：5 日份额流入/流出前三、P2 覆盖数与未进榜名单、萌芽前五、以及「得分最高的 X 分 vs 入榜末位 Y 分」都是现算的；只有资金流与板块涨幅那几句是手写。

所有数字必须来自当日缓存，禁止把上一交易日的数字和板块名直接沿用。

**写作分层与去重（2026-12-16 起，提示词 §10-G 同口径）**：L1 首屏（`verdict`）只给结论、仓位与最关键风险；L2 导语（`market_regime.narrative` / 主线 `narrative` / `rotation.narrative`）只解释「为什么、变了什么」，不逐项复述卡片、表格与因子拆解；L3 明细（`drivers` / `leaders` / `invalidation` / `watch` / `risks` / `notes`）供复核。硬上限：`core_thesis` ≤420 字符、`points` ≤4 条（title ≤60/detail ≤110）、导语 ≤600 字符、主线 narrative 四字段各 ≤320 字符（约 150 汉字）、`mainlines[].name` ≤30 字符；同一硬数字（小数或 ≥3 位整数，非年份）在正文最多出现 2 次。完整证据与数值放 `drivers` / 表格 / `metrics`，不在正文重复。

**改完自检**：`python -m pipeline.lint_prose --as-of <as_of>`。它会抓「板块名后面跟着上一期的分数」这类 schema 与占位符检查都发现不了的残留——11-10 的 `rotation.narrative` 就有过一句「影视院线 78.83、游戏Ⅱ 77.03 都停在一条闸门」；同时校验上述篇幅上限与正文数字重复（超过即退出码 1，必须删改，不可绕过）。

### 6. 组装报告

```powershell
python -m pipeline.build_v16 --as-of <as_of> --top-n <n>
```

`n` = 阶段可判定的主线条数，**上限 8**（`schema.mainlines.maxItems`，超了直接校验失败）。`stage=None` 的板块不能进 mainlines，`--top-n` 不要放大到包含它们；不合格就少输出，不凑数。

本期实测：阶段可判定 10 条、按上限输出 8 条，第 9/10 名（休闲食品、航空机场）由 `build_v16` 自动写进 `rotation.emerging`，`signal` 会注明「2 条闸门、阶段为 X，但综合分排第 N，被 TOP_N 截断」——**不会静默消失**，不必手工补。

文案里的「比较级」表述（最大 / 最小 / 垫底 / 唯一）是**硬绑定当期候选集**的：`--top-n` 从 5 改到 8，`rs`、`Δ5`、成交额的名次全变。改 `n` 之后必须重新核对这类措辞，或直接改成不带排名的中性表述。

### 7. 生成并发布

```powershell
python -m pipeline.embed_report --as-of <as_of> --publish
```

`--publish` 会同时覆盖 `public/radar/index.html`（`/mainline` 的 iframe 源）与 `dist/radar/index.html`（已构建产物），**并逐份校验 md5**，任一份不一致直接 `SystemExit`。手写 `Copy-Item` 两遍容易漏其中一份，漏了就是线上继续显示上一期。

`embed_report` 每次都会重新读 `prompt/` 与 `schema/` 生成 `EMBEDDED`，所以改提示词或 schema 后**不需要**先跑 `build_embed.py`；那个脚本只是把同样的内容写回 `index.html` 本身，供直接打开模板时查看。

发布后确认页脚「页面构建」是本次时间：页面用 `BUILD_ID` 区分 localStorage 草稿，跨构建的旧草稿会被忽略并在体检里留一条「说明 · 草稿」；构建戳不对说明打开的是旧文件。

### 8. 校验

```powershell
python -c "import json,jsonschema as j; s=json.load(open('schema/ashare-mainline.schema.json',encoding='utf-8')); d=json.load(open('aml-<YYYYMMDD>-v16.json',encoding='utf-8')); j.Draft7Validator(s).validate(d); print('schema ok')"
python -m pipeline.fields_doc --check
python -m pipeline.lint_prose --as-of <as_of>
```

`fields_doc --check` 校验 prompt / SKILL 的枚举表是否与 schema 同步，退出码非 0 就先 `--write` 再继续。
若提示 `[drift] 镜像未同步：.trae\skills\...`，说明项目里另有一份 Trae 技能副本与 `.workbuddy` 不一致，跑 `python -m pipeline.fields_doc --mirror` 整份覆盖（`.workbuddy` 是真源，其余是镜像）。

`lint_prose` 查四类 **schema 与占位符检查都管不到**的过期文案：①板块名后面的分数与当日不符；②`N 因子` 与权重表不一致；③`xx.xx 分` 不在当日任何板块的分数里；④`rotation.timeline` 的日期不在最近 6 个交易日。11-10 的 `rotation.narrative` 就残留过上一期的「影视院线 78.83、游戏Ⅱ 77.03」，是它抓出来的。退出码 1 即返工，不要绕过。

再确认：`data_quality.notes` 无过期数字、`emerging` 覆盖“1 条闸门”与“闸门够但阶段无法判定”、正文无 `None` / `TODO` / 占位符。

文件层校验（比浏览器更快定位「页面没更新」）：

```bash
curl -s http://localhost:8080/radar/index.html | grep -o "BUILD_ID = '[^']*'"
```

构建戳必须是本次时间。页面用 `BUILD_ID` 区分 localStorage 草稿；**iframe 的 src 是 `/radar/index.html`，
不是 `/radar/`**——`/radar/` 会落到 SPA 兜底返回站内首页，看着 200 但根本不是报告。最后用浏览器打开
`http://localhost:8080/mainline`，确认日期、主线卡片、蜂巢链接与控制台。

## 字段枚举（以 schema 为准，勿手抄）

枚举只在 `schema/ashare-mainline.schema.json` 里定义。下表由
`python -m pipeline.fields_doc --write` 生成，**不要手工编辑标记块内部**；
`python -m pipeline.fields_doc --check` 校验 prompt / SKILL 是否与 schema 同步（不同步退出码 1）。

写 `content.py` 时最常踩的四个坑：`theme_type` 只有 `industry/concept/style`（写 `theme` 会失败）、
`drivers[].type` 只有 `policy/industry/earnings/event/liquidity`（资金流写 `liquidity`，
写 `fundflow`/`company`/`risk` 会失败）、`stage` 不允许 `null`（判据不足改列 `emerging`）、
`verdict.stance` 只有三档。

<!-- ENUMS:BEGIN 由 python -m pipeline.fields_doc --write 生成，勿手改 -->

| 字段 | 允许值 | 说明 |
|---|---|---|
| `meta.data_mode` | `live` / `delayed` / `demo` | `live` 为盘后实测，`delayed` 为延时源，`demo` 仅用于模板 |
| `market_regime.phase` | `risk_on` / `risk_off` / `structural` / `choppy` / `null` | 由广度、量能、两融三者共同判定，不由单一指标决定 |
| `market_regime.leverage.scope` | `cn_all` / `hs` / `sse` / `szse` / `null` | 口径一次性选定，同一期不得混算沪深北与单市 |
| `market_regime.leverage.trend` | `deleveraging` / `stable` / `releveraging` / `null` | 由 `chg_20d` 机械映射：≤ −3% → deleveraging，≥ +3% → releveraging，其间为 stable |
| `verdict.stance` | `offensive` / `balanced` / `defensive` | 仓位档位：offensive 七成以上、balanced 五到六成、defensive 三成以下 |
| `mainlines[].stage` | `ignition` / `expansion` / `trend` / `acceleration` / `divergence` / `fade` | 六阶段。**`stage` 不允许 null**：判据不足的板块写 null 时改用 `rotation.emerging`，不得进 `mainlines` |
| `mainlines[].theme_type` | `industry` / `concept` / `style` / `null` | 行业型 / 概念型 / 风格型。描述主线**本身**的类别，与 `drivers[].type` 的驱动来源不是一回事 |
| `mainlines[].drivers[].type` | `policy` / `industry` / `earnings` / `event` / `liquidity` | 驱动来源。资金流用 `liquidity`，公司事件用 `event`，**不要自造 `fundflow` / `company` / `risk`** |
| `mainlines[].leaders[].role` | `leader` / `core` / `follower` / `null` | leader 为板块龙头，core 为核心跟风，follower 为扩散标的 |
| `mainlines[].score_breakdown[].key` | `rs` / `persistence` / `volume` / `breadth` / `fundflow` / `narrative` / `null` | 六因子键名，须与权重表一一对应 |
| `rotation.timeline[].impact` | `positive` / `negative` / `neutral` / `null` | 对主线的影响方向，不是涨跌方向 |
| `risks[].level` | `high` / `medium` / `low` | high 需给出对冲动作，medium 需给出观察条件，low 仅提示 |
| `data_quality.status` | `ok` / `partial` / `degraded` / `null` | partial 需在 `notes` 写明缺什么、缺多久 |
| `data_quality.sources[].reliability` | `high` / `medium` / `low` / `null` | 与 `data_quality.notes` 的取数交叉校验说明保持一致 |
| `data_quality.coverage_detail[].state` | `full` / `degraded` / `missing` | full 为全量取到，degraded 为代理指标，missing 为未取到 |

<!-- ENUMS:END -->

## 质量红线

- 只输出阶段 2/3、2/4、2/5 可判定的板块；阶段判据不足时写 `null` 并进 `rotation.emerging`，不猜。
- 闸门 ≥2 条才可入主线；`top-n` 只是展示上限，不是放宽阈值。
- 拥挤惩罚 R1/R2/R3 照常生效，`score` 必须等于“贡献之和 − 惩罚”。
- 叙事分与 `drivers` 条数、来源等级必须自洽。
- 数据缺口如实写进 `data_quality`，两融未取时 `leverage=null`。
- `rank_change` 只与上一期**报告**（`aml-*.json`）比：分母都是入榜主线，同口径；上一期未入榜写 `null`（含义是新入榜），**不要写 0**（0 表示名次没变）。changelog 里的「分数变动」另取 `score-*.json` 的上一个交易日，两套基线不要混用。

## 常见坑

- PowerShell 5 不支持 `&&`，用 `;` 或分两条命令。
- **端口**：dev 是 `8080`（`server.port`），preview 是 `4173`。5173 被本机另一个项目占用，`/mainline` 也返回 200，拿它验证必然误判成「页面没更新」。`127.0.0.1:8080` 可能 502（只监听 IPv6），用 `localhost`。
- `daily --until score` 之后若补过板块（`extra`）或改过叙事分，必须重跑 `score` 再 `build_v16`，否则缓存分数与重算分数不一致，组装阶段断言失败。
- `daily --dry-run` 会在 `pipeline/cache/` 写 `daily-*.log`，用完删除。
- `pipeline.selftest` 的 `AS_OF` 固定为 2026-10-30，只用于模板回归，不要用当天数据跑。
- `daily --until report` 会重跑全部取数并自动补 `extra`；若已分段执行过 score/extra，改用 `build_v16` + `embed_report`，避免重复拉数。
- `tools/ashare-mainline/index.html` 只是空白模板，直接复制会把旧报告带上页面；发布必须复制当天的 `report-<date>.html`。
- `Grep` 对 `public/radar/index.html` 的单行 `EMBEDDED` 可能匹配异常，校验时用 Python 解析或浏览器实际渲染。

## 跨 Agent 使用

同一份目录可直接用于 Trae 与 WorkBuddy，格式一致，差异只在技能根目录：

- 本项目 Trae `<REPO>\.trae\skills\ashare-mainline-analysis\`
- 本项目 WorkBuddy `<REPO>\.workbuddy\skills\ashare-mainline-analysis\`
- 用户级全局（可选）Trae CN `<userHome>\.trae-cn\skills\`、WorkBuddy `<userHome>\.workbuddy\skills\`

复制整个目录（含 SKILL.md）即可，无需改内容；目标已存在时先确认再覆盖。通用的只是“安装与触发”这一层，分析脚本和数据仍在 `<REPO>/tools/ashare-mainline/`；换到没有该目录的仓库时，先把脚本包一并带上，否则只能跳过执行步骤。

## 交付

- `tools/ashare-mainline/aml-<YYYYMMDD>-v16.json`
- `tools/ashare-mainline/report-<as_of>.html`
- `public/radar/index.html` 与 `dist/radar/index.html` 已同步当天报告（两份 md5 应相同），`/mainline` 可直接查看

汇报给用户时给出：市场状态一句话、入榜主线与分数/阶段、萌芽近失、仓位与触发条件、数据质量缺口。
