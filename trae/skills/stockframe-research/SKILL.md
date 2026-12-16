---
name: stockframe-research
description: 执行个股研究复核台（stockframe）的完整分析流程：启动本地引擎、按代码/名称自动取数、8 层评分出报告，并把页面快照同步到 /stock（个股分析）页面。当用户要求分析某只 A 股、跑个股复核报告、更新个股分析页时使用。不输出买卖或点位建议。
---

# 个股研究复核（stockframe）

## 资产位置

- 引擎与提示词 `tools/stockframe/`（Python 3.10+，仅标准库；`jsonschema`/`pypdf` 可选）
- 判断层提示词 `tools/stockframe/prompts.txt`、`tools/stockframe/prompt_three_grades.md`
- 输入/输出契约 `tools/stockframe/schema/report_schema.json`
- 界面模板 `tools/stockframe/web/app.template.html` → 产物 `tools/stockframe/web/index.html`
- 页面发布 `public/stockframe/index.html`，入口 `src/pages/stock/StockPage.vue`（iframe）
- 接口代理 `/stockframe-api` → `http://127.0.0.1:8770/api`（见 `vite.config.ts`）

## 前置检查

1. `python --version` 确认 ≥3.10；无需安装第三方包。
2. 开发服务是否已在 `http://localhost:8080` 运行；已在运行就不要重复启动。
3. 引擎未启动时页面会退化为内置快照，这是正常降级，不是故障。

## 执行流程

### 1. 启动引擎

在仓库根目录直接运行（推荐）：

```powershell
pnpm dev:stockframe
```

该脚本调用 `tools/stockframe/tools/service/start.pyw`，日志写入 `tools/stockframe/logs/server.log`；端口已被占用时会直接退出（退出码 0，视为已满足），不会起第二个实例。

需要同时启动 web、api 与引擎时用 `pnpm dev:all`。

也可以在前台启动并查看输出：

```powershell
cd tools/stockframe
$env:PYTHONPATH='src'; python -m stockframe.server
```

健康检查：`curl http://localhost:8080/stockframe-api/api/health` 应返回 `{"ok":true,...}`。


### 2. 分析标的

- 交互：打开 `/stock`，顶栏输入代码或名称 → 选候选 → 点「分析」。
- API：`POST /api/fetch {query, analysis_date}` 取数并返回缺口，再 `POST /api/analyze {input}` 出报告。
- 命令行：`PYTHONPATH=src python -m stockframe.cli examples/sample_input.json -o out/report.json --md out/report.md`。

`analysis_date` 指定历史时点时必须遵守 PIT：未来才披露的报告不会使用；`available_at > analysis_date` 抛 `LookAheadError`，L4 传闻抛 `ProvenanceError`。

### 3. 判断层补录

自动模式通常覆盖 35/39 字段，剩余 4 项 `kind=judgement`（政策取向、渗透空间、逻辑强度、一句话本质）必须人工填。档位按 `(档−1)×2.5` 换算；口径见 `prompts.txt` 与 `docs/02_scoring_guide.md`。代理项（proxy）采信前必须复核。

### 4. 同步页面快照（可选）

样例或快照需要更新时：

```powershell
python tools/build_ui.py
Copy-Item tools/stockframe/web/index.html public/stockframe/index.html -Force
python tools/build_ui.py --check
```

### 5. 验收

```powershell
python tools/acceptance.py      # 在 tools/stockframe 下执行，36 项机检 + 单测
pnpm lint; pnpm typecheck; pnpm test; pnpm build
```

## 硬规则

- 只输出研究分桶（入池/观察/回避/人工复核）与条件化结论，禁止买卖、加减仓、点位、仓位建议。
- `DCF_INFEASIBLE` 不调参硬凑：返回半成品输入交人工修正 DCF 假设。
- 闸门覆盖率不足 60% 时结论落 `人工复核 / R7_COVERAGE`，不得绕过。
- 字段账本必须对平：界面 `N/39` 加缺口数恒等于 39。
