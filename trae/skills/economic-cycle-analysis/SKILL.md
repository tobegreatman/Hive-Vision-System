---
name: economic-cycle-analysis
description: 执行经济周期定位的完整分析流程：按发布日历取数、四周期相位定位、24 行业三层标注、嵌套研判，产出 JSON 报告并同步到 /cycle 页面。当用户要求更新经济周期定位、跑周期报告、复核基钦/朱格拉/库兹涅茨/康波阶段时使用。不用于普通行情问答。
---

# 经济周期定位（Cycle Determination）

## 资产位置

- 提示词工具箱 `tools/cycle-determination/prompt/周期定位提示词.md`（总提示词 + 分周期深挖 + 嵌套研判）
- 报告页模板 `tools/cycle-determination/dashboard.html`
- 页面设计规范 `tools/cycle-determination/DESIGN.md`
- 数据样例 `tools/cycle-determination/samples/`
- 配套报告样例 `tools/cycle-determination/reports/周期定位报告-2026-11.md`
- 注入脚本 `tools/cycle-determination/build_embed.py`
- 页面入口 `src/pages/cycle/CyclePage.vue`，实际渲染 `public/cycle/index.html`（iframe）
- 数据契约见提示词「输出契约 / 字段约束」（schema 2.1）

## 仓库定位（可移植）

1. 环境变量 `ECONOMIC_CYCLE_REPO` 优先；
2. 否则当前目录若包含 `tools/cycle-determination/build_embed.py`，当前目录即 `<REPO>`；
3. 否则向父目录逐级查找该文件；
4. 都找不到就向用户确认仓库路径，不要猜。

下文所有 `tools/cycle-determination` 均相对 `<REPO>`。

## 前置检查

1. `python --version` 确认 ≥3.10；脚本仅用标准库。
2. 确认 `public/cycle/index.html` 存在；缺失时先跑一次 `build_embed.py` 生成。
3. 开发服务是否已在 `http://localhost:8080` 运行；已在运行就不要重复启动。

## 执行流程

### 1. 确定时点与发布日历（S0）

以报告时点 T 为基准，逐项裁定必查指标属于「已发布已获取 / pending / missing」。
T 早于发布窗口的指标归 `meta.pending_data`，不得用上期值冒充本期。
每月 9–15 日为中国宏观集中发布窗口，优先把报告安排在窗口之后。

### 2. 取数（S1）

按提示词 D1–D8 执行：官方源优先、批量取数、核心锚定集（≤10 个）必须在线核验、
同一域名连续请求 ≤2 次。每个数据点必须是「指标名 + 读数 + 数据月份」。

### 3. 四周期定位（S2）

每个周期先填 `meta.anchors`（锚定指标 / 月份 / 读数 / kind / 误差），再定 `phase`。
`phase` 与 `stage` 必须满足提示词里的固定映射：

| 相位区间 | 基钦 | 朱格拉 | 库兹涅茨 | 康波 |
|---|---|---|---|---|
| 0–0.25 | 被动去库 | 复苏期 | 底部盘整段 | 复苏 |
| 0.25–0.5 | 主动补库 | 扩张期 | 上行段 | 繁荣 |
| 0.5–0.75 | 被动补库 | 见顶期 | 见顶回落段 | 衰退 |
| 0.75–1 | 主动去库 | 出清期 | 下行出清段 | 萧条 |

### 4. 行业分层与嵌套（S3/S4）

- 24 个行业逐一覆盖，不得合并；每层术语用封闭集，不适用填「—」。
- 至少 12 个行业给出当期读数，上游/中游关键 10 个必须覆盖；不足项写入 `meta.weak_evidence`。
- 四周期相位叠加，从「共振下行 / 错位运行 / 共振复苏」三选一，给出历史类比与
  股/债/商品/现金/黄金含义。
- `top3` 恰好 3 项，`watchlist` 恰好 5 项，`action` 用「倾向词——一句话逻辑」。

### 5. 保存 JSON

把报告末尾的 `json` 代码块保存为：

```
tools/cycle-determination/reports/cycle-<YYYY-MM>.json
```

### 6. 注入并发布

```powershell
python tools/cycle-determination/build_embed.py --data tools/cycle-determination/reports/cycle-<YYYY-MM>.json
```

脚本会硬校验：四周期 phase 在 0–1、每周期 evidence ≥3、24 行业、TOP3×3、watchlist×5、
nesting 存在。校验失败直接退出。仓库存在 `dist/` 时同时覆盖 `dist/cycle/index.html`。

### 7. 验收

1. 打开 `http://localhost:8080/cycle`，确认期数（revision）、四周期卡片、波形叠加、
   数据质量体检、24 行业热力表、TOP3、资产跟踪与提示词模板均渲染正常。
2. 页面内「导入数据」只用于临时预览（localStorage），不作为发布依据。
3. 运行 `pnpm lint; pnpm typecheck` 确认前端改动无回归。

## 质量红线

- 禁止用 `phase × length_years` 反推起点当作实测数据；`kind=inferred` 的周期置信度 ≤ 中。
- `pending` 与 `missing` 互斥；未发布不得写成缺失，也不得用上期值顶替。
- `stage`（含前/中/后段后缀）必须与 `phase` 一致；术语不得自造或混用。
- 24 行业不得缺项、不得合并；TOP3 与 watchlist 数量固定。
- 证据必须带数据月份；无当期读数的判断标注「依据薄弱」并写入 `meta.weak_evidence`。
- JSON 与 Markdown 报告结论必须一致；不一致以数据证据为准回改正文。

## 常见坑

- 页面 localStorage 会优先加载草稿：内置 revision 更高时才会丢弃旧草稿；发布后仍看到旧数据，
  先确认 `public/cycle/index.html` 的 `demo-data` 是否已更新。
- 只改 `public/cycle/index.html` 而没同步 `dist/cycle/index.html`，本地构建产物会继续显示旧一期。
- PowerShell 5 不支持 `&&`，用 `;` 或分两条命令。
- 提示词模板在页面内有三个 Tab（总提示词 / 分周期深挖 / 嵌套研判），与 md 文件同步维护。

## 交付

- `tools/cycle-determination/reports/cycle-<YYYY-MM>.json`
- `public/cycle/index.html` 与 `dist/cycle/index.html` 已同步本期数据
- `/cycle` 可直接查看，工作台入口「04 · 经济周期」可进入

汇报给用户时给出：四周期阶段与相位、嵌套状态、TOP3 行业与动作、数据缺口（pending/missing/weak）。
