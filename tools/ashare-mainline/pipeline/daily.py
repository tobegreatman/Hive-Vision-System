"""一键跑完当日主线分析：日期自动推导，日期只解析一次。

为什么要有这一层：手工跑要记 9 条命令和它们的先后顺序，且 extra 的板块名单靠人工挑。
任何一处漏改 --as-of，就会出现「面板是今天、组装是昨天」的错配——这类错误不报错，只是数字悄悄错。

设计要点：
1. **日期只解析一次**（`day.resolve`），随后作为参数传给每个子步骤。避免跑到跨零点时，
   前半程用 T 日、后半程用 T+1 日。
2. 子步骤用独立进程跑，某步失败即停，日志落 `cache/daily-<as_of>.log`，便于定位。
3. `extra` 的板块名单由规则自动生成（P1/P3 命中或近失），不再人工填。
4. `narrative` 分依赖证据链判断，脚本只能检测缺失并告警，不能替你打分。它权重 0、不进总分，
   缺了不会让分数偏低，只会让 TOP_N 边界失去裁决依据、emerging 少一列标注；
   所以停在 `--until score` 更适合「先看数据、再登记证据台账」的工作流。

用法：
    python -m pipeline.daily                    # 全自动：最近已收盘交易日，跑到成品页（不发布）
    python -m pipeline.daily --publish          # 校验通过后同步到 public/radar 与 dist/radar
    python -m pipeline.daily --until score      # 只取数算分，留出写叙事的时间
    python -m pipeline.daily --as-of 2026-11-02 # 重跑指定日
    python -m pipeline.daily --dry-run          # 只打印将执行的命令
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pipeline import day, panel, regime  # noqa: E402

C = ROOT / "pipeline" / "cache"


def run_step(name: str, mod: str, extra: list[str], as_of: str, log, dry: bool) -> bool:
    cmd = [sys.executable, "-m", f"pipeline.{mod}", "--as-of", as_of, *extra]
    print(f"\n[{name}] {' '.join(cmd[1:])}", flush=True)
    log.write(f"\n=== {name} :: {' '.join(cmd)}\n")
    if dry:
        return True
    t0 = time.time()
    p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = (p.stdout or "") + (p.stderr or "")
    log.write(out)
    tail = [ln for ln in out.strip().splitlines() if ln.strip()][-6:]
    for ln in tail:
        print("   " + ln)
    print(f"   -> {'ok' if p.returncode == 0 else 'FAIL'} {time.time() - t0:.1f}s")
    return p.returncode == 0


def auto_boards(as_of: str, limit: int) -> list[str]:
    """按规则挑出「值得补算 P2」的板块，替代人工填名单。

    优先 P1 或 P3 已成立（只差 P2 就能凑够两条闸门）的板块，其次是近失板块。
    """
    f = C / f"factors-{as_of}.json"
    if not f.exists():
        return []
    rows = list(json.loads(f.read_text(encoding="utf-8"))["rows"].values())
    # P2 已算过的板块不重复拉 K 线，来源有两处：run 的 gates（闸门候选）与 extra 的 rows（近失板块）
    done: set[str] = set()
    e = C / f"extra-{as_of}.json"
    if e.exists():
        done |= set(json.loads(e.read_text(encoding="utf-8")).get("rows") or {})
    r = C / f"run-{as_of}.json"
    # 阈值必须跟 run 当期 regime 一致，否则补算名单会按另一档闸门挑板块
    th = dict(regime.THRESHOLDS["neutral"])
    if r.exists():
        run = json.loads(r.read_text(encoding="utf-8"))
        th = run.get("thresholds") or (run.get("regime") or {}).get("thresholds") or th
        done |= {g["code"] for g in run.get("gates", [])
                 if (g.get("valid") or 0) >= 10 and not g.get("degraded")}

    def score(v: dict) -> tuple:
        p1 = (v["days_top10_20"] or 0) >= 6 and (v["consecutive_top10"] or 0) >= 2
        p3 = panel.p3_pass(v.get("share_chg_5"), v.get("share_pct_250"),
                           v.get("share_samples"), th["p3_share_chg_5"])
        return (int(p1) + int(p3), v["days_top10_20"] or 0, v["share_chg_5"] or 0, v["chg_20d"] or 0)

    cand = [v for v in rows if v["code"] not in done
            and ((v["days_top10_20"] or 0) >= 5 or (v["share_chg_5"] or 0) >= 0.003)]
    cand.sort(key=score, reverse=True)
    if len(cand) > limit:
        dropped = [v["name"] for v in cand[limit:]]
        print(f"  [warn] 近失板块 {len(cand)} 个，超过上限 {limit}，"
              f"本次不补：{'、'.join(dropped[:8])}{'…' if len(dropped) > 8 else ''}")
    return [v["name"] for v in cand[:limit]]


def main() -> int:
    ap = argparse.ArgumentParser()
    day.add_as_of(ap)
    ap.add_argument("--max-boards", type=int, default=20,
                    help="自动补算 P2 的板块上限（每个板块约 5~15 秒）。默认 20 而不是 12："
                         "近失板块常年在 12~16 个之间，卡 12 会把排在尾部的候选（如半导体）"
                         "静默丢掉，导致它们连闸门都无法判定")
    ap.add_argument("--until", default="report", choices=["factors", "score", "report"])
    ap.add_argument("--no-extra", action="store_true",
                    help="跳过近失板块 P2 补算（省 1~2 分钟，但 score 只覆盖 run 的闸门候选，"
                         "之后组装前必须补跑 extra + score）")
    ap.add_argument("--top-n", type=int, default=0,
                    help="入榜主线上限，透传给 build_v16；默认 0 = 取全部阶段可判定的板块，"
                         "不按固定条数截断，避免第二条主线被默认值挡掉")
    ap.add_argument("--publish", action="store_true",
                    help="组装与校验通过后同步到 public/radar 与 dist/radar；默认只生成成品页，"
                         "发布需显式加此参数")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    as_of = day.resolve(args.as_of)          # 全程唯一的一次解析
    warn = day.warn_if_early()
    print(f"基准交易日：{as_of}" + ("（自动推导）" if args.as_of in (None, "", "auto") else ""))
    if warn:
        print(f"[warn] {warn}")

    log_path = C / (f"daily-{as_of}-dryrun.log" if args.dry_run else f"daily-{as_of}.log")
    log_path.parent.mkdir(exist_ok=True)
    log = open(log_path, "w", encoding="utf-8")
    log.write(f"as_of={as_of} until={args.until} start={time.strftime('%Y-%m-%dT%H:%M:%S')}\n")
    t_all = time.time()

    base = [("取数面板", "run", []), ("涨停池", "limitpool", []),
            ("指数", "indices", []), ("因子横截面", "factors", [])]

    for name, mod, ext in base:
        if not run_step(name, mod, ext, as_of, log, args.dry_run):
            print(f"\n[STOP] {name} 失败，日志见 {log_path.relative_to(ROOT)}")
            log.close()
            return 1

    # 两融不算在 base 里：它是市场级辅助数据，不是打分输入，失败不该阻断主流程。
    # 之前日更完全没有这一步，于是 margin-<as_of>.json 只在手工跑时才落盘——
    # 11-04 之后连续三期缺失，报告只能写「本期未取」。缺失由 build_v16 的
    # margin.load_carried 兜底（沿用 ≤3 个交易日的最近缓存），这里只负责按期取数。
    if not run_step("两融", "margin", [], as_of, log, args.dry_run):
        print("[warn] 两融取数失败，组装时沿用最近一期缓存（滞后 ≤3 个交易日），并在 coverage 记降级")

    if args.until == "factors":
        print(f"\n已停在 factors。接下来：python -m pipeline.daily --as-of {as_of} --until score")
        log.close()
        return 0

    # score 必须排在 extra 之后。
    #
    # score 的 gated 池 = run 的闸门候选 + extra-<as_of>.json 里的近失板块。
    # 原来 score 排在这里（extra 之前），于是它只能读到**上一轮**的 extra 文件：
    # 只要 auto_boards 当天补了新板块（11-05 重跑补了能源金属、化学制品），
    # score 的 rows 里就没有它们，build_v16 在 sc_by[code] 上直接 KeyError 崩栈。
    # 这不是数据问题，是顺序问题——同一天重跑一次就会撞上。
    if args.no_extra:
        print("\n[skip] --no-extra：跳过近失板块 P2，score 只覆盖 run 的闸门候选")
    else:
        boards = auto_boards(as_of, args.max_boards)
        if boards:
            print(f"\n[auto] 补算 P2 的板块 {len(boards)} 个：{'、'.join(boards)}")
            if not run_step("近失板块 P2", "extra", ["--boards", ",".join(boards)], as_of, log, args.dry_run):
                print(f"\n[STOP] extra 失败，日志见 {log_path.relative_to(ROOT)}")
                log.close()
                return 1
        else:
            print("\n[auto] 无需要补算的板块（factors 缓存缺失或已全部计算）")

    if not run_step("六因子打分", "score", [], as_of, log, args.dry_run):
        print(f"\n[STOP] 六因子打分 失败，日志见 {log_path.relative_to(ROOT)}")
        log.close()
        return 1

    # 阶段影子快照：只读归档，不进报告、不改主榜；失败只告警，不阻断后续组装。
    # 放在 score 之后而不是尾部，是为了 `--until score` 停下的日子也能积累前向样本。
    if not run_step("阶段影子快照", "stage_shadow", [], as_of, log, args.dry_run):
        print("[warn] 阶段影子快照失败，不影响主报告")

    if args.until == "score":
        print(f"\n已停在 score。接下来：填 templates/narrative.json 的 \"{as_of}\" 条目，"
              f"再跑 python -m pipeline.daily --as-of {as_of} --until report")
        log.close()
        return 0

    # 叙事分不进总分（权重 0），缺了不会让分数偏低，但会让边界裁决与 emerging 标注失效
    nfile = ROOT / "pipeline" / "templates" / "narrative.json"
    saved = json.loads(nfile.read_text(encoding="utf-8")) if nfile.exists() else {}
    if as_of not in saved:
        print(f"\n[warn] templates/narrative.json 无 {as_of} 条目：候选池的叙事分将全部写 null，"
              f"TOP_N 边界只能按分数裁决，emerging 也拿不到「叙事强但闸门不足」的标注。"
              f"不影响总分（权重 0），但建议先补证据台账再组装。")

    # P2 只对「P1 或 P3 已通过」的板块计算（run 里做的就是这件事），近失板块由 extra 按需补。
    # 曾经有一版 p2full 想把 128 个板块全覆盖，2026-12-10 论证后删除：一条板块要凑够
    # 两条闸门，必须先有 P1 或 P3；而 run 已对全样本穷举 P1/P3，只有 8 个板块能过其一。
    # 其余 120 个 P1、P3 双双为假，闸门数上限就是 1，P2 算不算都改变不了任何结论——
    # 那 40 分钟的取数（5659 只成分股 × 21 根日线）换来 0 条结论变化。

    # iFinD 指数 PE 分位：MCP 只走 agent 托管通道，daily 本身取不到这些数。
    # 这里只做「原始快照 → 正式缓存」的本地转正；快照不在就明确告警，
    # 由 build_v16 退到「沿用 3 个交易日内缓存」，再没有就如实记 missing（不编数）。
    try:
        from pipeline import index_pe
        if index_pe.path(as_of).exists():
            print("\n[ok] 指数 PE 分位：已有当日正式缓存")
        elif index_pe.raw_path(as_of).exists():
            _pe = index_pe.ingest(as_of)
            print(f"\n[ok] 指数 PE 分位：原始快照已转正（{len(_pe['items'])} 个指数）")
        else:
            print(f"\n[warn] 指数 PE 分位：无 {as_of} 的 iFinD 原始快照，"
                  f"将沿用 3 个交易日内缓存或记 missing。"
                  f"补数：让 agent 取数后写入 {index_pe.raw_path(as_of).name}")
    except Exception as exc:  # 转正失败不该拖停报告：build 层还能沿用或记 missing
        print(f"\n[warn] 指数 PE 分位转正失败（{exc}），build 将按沿用/缺失处理")

    tail = [("全市场广度", "breadth", ["--verify", "--cache"]),
            ("组装 v1.6", "build_v16", ["--top-n", str(args.top_n)]),
            ("发布前校验", "validate", []),
            # 发布是唯一对外可见的动作，默认不做：只有显式 --publish 才覆盖 public/radar 与 dist/radar
            ("成品页" + ("与发布" if args.publish else ""), "embed_report",
             ["--publish"] if args.publish else [])]
    for name, mod, ext in tail:
        if not run_step(name, mod, ext, as_of, log, args.dry_run):
            print(f"\n[STOP] {name} 失败，日志见 {log_path.relative_to(ROOT)}")
            log.close()
            return 1

    out = ROOT / f"aml-{as_of.replace('-', '')}-v16.json"
    page = ROOT / f"report-{as_of}.html"
    print(f"\n完成，用时 {time.time() - t_all:.0f}s")
    for p in (out, page):
        if p.exists():
            print(f"  {p.name}  {len(p.read_text(encoding='utf-8'))} 字符")
    print(f"  日志 {log_path.relative_to(ROOT)}")
    if not args.publish:
        print(f"  未发布：确认页面无误后运行 python -m pipeline.embed_report --as-of {as_of} --publish")
    log.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
