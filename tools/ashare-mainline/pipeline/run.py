"""每日取数编排。

    python -m pipeline.run --as-of 2026-10-30

产出 pipeline/cache/run-<as_of>.json：面板摘要、P1/P3 全样本、候选板块的 P2、
三闸门矩阵，以及逐阶段耗时。报告生成端只需读这个文件，不必再碰网络。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pipeline import (cacheio, contract, day, http, kline, panel, quotes,  # noqa: E402
                      regime, universe, westock)

SINCE = "2025-09-15"
P1_DAYS, P1_STREAK = 6, 2
CACHE = ROOT / "pipeline" / "cache"


def estimate_requests(as_of: str) -> int:
    """计划请求数：优先用上一轮同基准日的实测值，再打 4% 余量往下取。

    为什么要往下取：`plan()` 用「剩余时间 ÷ 剩余请求数」定 gap，估计偏大就会提前
    跑完，40 秒下限落空；估计偏小只会略微拖长，方向是安全的。所以这里做**保守低估**。
    """
    prev = CACHE / f"run-{as_of}.json"
    try:
        ok = int(((json.loads(prev.read_text(encoding="utf-8")).get("requests") or {})
                  .get("ok") or 0))
    except (OSError, ValueError, TypeError):
        ok = 0
    return max(8, int(ok * 0.96)) if ok else 160


class Timer:
    def __init__(self) -> None:
        self.rows: list[tuple[str, float, str]] = []
        self._t = time.time()

    def mark(self, name: str, note: str = "") -> None:
        now = time.time()
        self.rows.append((name, now - self._t, note))
        self._t = now

    def table(self) -> list[dict]:
        return [{"stage": n, "seconds": round(s, 2), "note": k} for n, s, k in self.rows]


def p1_metrics(panel_data: dict, code: str, n: int = 20) -> dict:
    return panel.top_days(panel_data, code, n=n, top=10)


def p3_metrics(panel_data: dict, code: str) -> dict:
    """P3 量能指标，走 panel.share_stats 的唯一实现（不再本地重算分位）。"""
    st = panel.share_stats(panel_data, code)
    return {
        "turnover_share": st["share"],
        "chg_5": st["share_chg_5"],
        "pct_250": st["share_pct_250"],
        "samples": st["samples"],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    day.add_as_of(ap)
    ap.add_argument("--since", default=SINCE)
    ap.add_argument("--workers", type=int, default=http.load_policy().workers)
    ap.add_argument("--rps", type=float, default=http.load_policy().max_rps)
    ap.add_argument("--min-span", type=float, default=http.load_policy().min_span,
                    help="整轮请求的最小铺开时长（秒）；0 关闭预算，只按 --rps 限速")
    ap.add_argument("--cache-ttl", type=float, default=0.0,
                    help="响应缓存 TTL（秒）。>0 时同一 URL 在 TTL 内复用，用于断点续跑；"
                         "分析口径要求全量真取，默认 0")
    ap.add_argument("--journal", default="",
                    help="逐请求 journal 落盘路径，默认 cache/http-<as_of>.jsonl")
    ap.add_argument("--no-journal", action="store_true")
    args = ap.parse_args()
    args.as_of = day.resolve(args.as_of)

    tm = Timer()
    jpath = (None if args.no_journal
             else Path(args.journal) if args.journal
             else CACHE / f"http-{args.as_of}.jsonl")
    if jpath:
        jpath.parent.mkdir(parents=True, exist_ok=True)
        jpath.write_text("", encoding="utf-8")
    cli = http.make_client(workers=args.workers, max_rps=args.rps,
                           min_span=args.min_span, cache_ttl=args.cache_ttl,
                           journal=jpath)

    print("=" * 62)
    print(f"主线取数 · {args.as_of}")
    print("=" * 62)
    print(f"  策略 并发 {cli.workers} / 上限 {cli.policy.max_rps} rps / "
          f"铺开 ≥{cli.policy.min_span:.0f}s / 缓存 TTL {cli.policy.cache_ttl:.0f}s")
    cli.plan(estimate_requests(args.as_of), note="(按上一轮实测数低估)")

    print("\n[1] 接口契约前置校验")
    t_start = time.time()
    try:
        _, degraded = contract.enforce(cli, contract.builtin(args.as_of, args.since))
    except contract.ContractError as e:
        print(f"\n{e}")
        print(f"\n在第 {time.time() - t_start:.2f} 秒中止，未发出任何全量请求。")
        return 2
    tm.mark("契约校验", f"可降级 {len(degraded)} 项" if degraded else "4 个源各 1 个样本")

    print("\n[2] 板块面板")
    p = panel.build(cli, args.as_of, args.since)
    # 面板当场落盘：下游 factors / build_report 都读这个 pkl。
    # 以前要另跑 build_panel_cache.py，等于把 128 个板块的日线再拉一遍——
    # 同一份数据两次全量请求，既浪费也是限流的主要来源。
    pkl = ROOT / "pipeline" / "cache" / f"panel-{args.as_of}.pkl"
    pkl.parent.mkdir(parents=True, exist_ok=True)
    p[cacheio.META] = cacheio.make_meta(args.as_of, cacheio.PANEL_RULE, since=args.since,
                                        boards=len(p["boards"]))
    cacheio.write_pickle(pkl, p)
    tm.mark("板块面板", f"{len(p['boards'])} 个现役板块 / {p['span']} 日")

    # 生存偏差：当期只对「今天还在更新」的板块拉历史，历史横截面天然缺掉已消失的板块。
    # 这里顺手落当日清单、并对 20/60/120/250 日前各发一次清单请求做锚点量化（共 5 次），
    # 失败不影响面板与闸门——但 build_v16 会在 data_quality.notes 里如实写明「未量化」。
    print("\n[2.6] 板块清单快照（生存偏差）")
    try:
        uni = universe.capture(cli, args.as_of, sorted(p["by_date"]))
        tm.mark("清单快照", f"当日 {uni['current']['count']} 个 / 锚点 {uni['drift']['anchors_ok']} 档")
    except Exception as e:  # noqa: BLE001 - 辅助数据，失败不应中断当日主线
        print(f"  ⚠ 清单快照失败：{e}（面板与闸门不受影响，报告将标注未量化）")
        tm.mark("清单快照", "失败")

    # 先定市场 regime，再算闸门：P2 的上涨/新高、P3 的 Δ5 都是绝对量，阈值要随
    # 进攻/震荡/防御三档变。判定只用面板，不额外发请求；结果落 regime-<as_of>.json，
    # score / build_v16 读同一份，避免两处各判一次得出不同结论。
    print("\n[2.5] 市场 regime")
    reg = regime.classify(p, args.as_of)
    regime.write(args.as_of, reg, pkl)
    th = reg["thresholds"]
    s = reg["signals"]
    print(f"  {reg['regime']}（{reg['label']}） 票 {reg['votes']:+d} | "
          f"基准20日 {(s['bench_20d'] or 0) * 100:+.2f}% / 上涨板块 "
          f"{(s['board_up_ratio'] or 0) * 100:.1f}% / 当日额÷20日均 "
          f"{s['amount_trend'] if s['amount_trend'] is not None else float('nan'):.3f}")
    print(f"  阈值 P2 上涨 {th['p2_up'] * 100:.0f}% / 新高 {th['p2_new_high'] * 100:.0f}% | "
          f"P3 Δ5 {th['p3_share_chg_5'] * 100:+.1f}pct")
    tm.mark("市场 regime", f"{reg['regime']} 票 {reg['votes']:+d}")

    print("\n[3] P1 / P3 全样本穷举")
    p1 = {b["code"]: p1_metrics(p, b["code"]) for b in p["boards"]}
    p3 = {b["code"]: p3_metrics(p, b["code"]) for b in p["boards"]}
    cand = []
    for b in p["boards"]:
        c = b["code"]
        m1, m3 = p1[c], p3[c]
        gate1 = m1["days_top10_20"] >= P1_DAYS and m1["consecutive_top10"] >= P1_STREAK
        gate3 = panel.p3_pass(m3["chg_5"], m3["pct_250"], m3["samples"],
                              th["p3_share_chg_5"])
        if gate1 or gate3:
            cand.append({"code": c, "name": b["name"], "p1": gate1, "p3": gate3, **m1, **m3})
    cand.sort(key=lambda x: (x["p1"] and x["p3"], x["p1"], x["p3"]), reverse=True)
    print(f"  P1 通过 {sum(1 for x in cand if x['p1'])} 个 | P3 通过 {sum(1 for x in cand if x['p3'])} 个 "
          f"| 任一通过 {len(cand)} 个")
    tm.mark("P1/P3 穷举", f"{len(p['boards'])} 个板块")

    # 面板拉完，真实板块数与候选数都已确定：按「已发 + 已知剩余」重算 gap。
    # K 线那一段的请求数事前不可知（取决于库内缺口），故意不计入——低估只会让
    # 整轮略微拖长，而高估会提前跑完、让 40 秒下限失效。
    cli.plan(cli.scheduled + len(cand) + 9, note="(成分+报价，K 线另计)")

    print("\n[4] 候选板块成分股")
    cons = {}
    for c in cand:
        url = (f"https://datacenter-web.eastmoney.com/api/data/v1/get?"
               f"reportName=RPT_BOARD_CONSTITUENT&columns=BOARD_CODE_BK,SECURITY_CODE"
               f"&pageNumber=1&pageSize=500&filter=(BOARD_CODE_BK%3D%22{c['code']}%22)")
        try:
            j = cli.get_json(url)
            rows = ((j.get("result") or {}).get("data")) or []
            cons[c["code"]] = [r["SECURITY_CODE"] for r in rows if r.get("SECURITY_CODE")]
        except Exception as e:  # noqa: BLE001
            print(f"  {c['name']} 成分拉取失败：{e}")
            cons[c["code"]] = []
    all_codes = list(dict.fromkeys(x for v in cons.values() for x in v))
    print(f"  {len(cons)} 个板块，去重后 {len(all_codes)} 只")
    # 成分表落盘：score.py 要按板块匹配涨停/炸板/连板，不能靠上一轮自测留下的旧文件。
    for k, v in cons.items():
        (ROOT / "pipeline" / "cache" / f"codes-{k}.json").write_text(
            json.dumps(v, ensure_ascii=False), encoding="utf-8")
    # 索引带日期。曾经是全局唯一的 codes-INDEX.json，一次历史回溯就会覆盖它，
    # 导致当天的 score 按另一天的候选名单取成分股（详见 score.py 同处注释）。
    (ROOT / "pipeline" / "cache" / f"codes-INDEX-{args.as_of}.json").write_text(
        json.dumps({c["code"]: c["name"] for c in cand}, ensure_ascii=False, indent=1), encoding="utf-8")
    tm.mark("成分股", f"{len(all_codes)} 只")

    print("\n[5] 批量报价")
    q = quotes.fetch(cli, all_codes)
    print(f"  {len(all_codes)} 只 -> 命中 {len(q)} 只 | 交易日 {quotes.trade_date(q)}")
    # 报价快照必须落盘：score.py 判龙头要按当日成交额排序，没有快照它就得自己再拉 9 次
    # （同一份数据两次全量请求）。盘后价格不变，同一轮内复用是安全的；跨轮由文件日期兜住。
    wrote, qd = quotes.save(CACHE, args.as_of, q)
    if not wrote:
        print(f"  ⚠ 快照未落盘：报价交易日 {qd} 与 as_of {args.as_of} 不一致。"
              f"回溯时上游只给最新报价，落成 quotes-{args.as_of}.json 会让下游按成交额选龙头时用错日期")
    tm.mark("批量报价", f"{(len(all_codes) + quotes.BATCH - 1) // quotes.BATCH} 次请求")

    # 旁路取数，不进 http 客户端的限速队列（CLI 自己的节奏），也不进闸门与打分——
    # 它只补 data_quality 里那条「全 A 创新高/新低家数」的欠账。失败不中止，
    # 让覆盖率如实记 missing，比拿别的日子的数糊上去要诚实。
    print("\n[5.5] 全 A 新高/新低（westock 旁路）")
    if not westock.available():
        print("  ⚠ westock CLI 未找到，本期该条记 missing（候选路径与 PATH 都没有）")
        tm.mark("全A新高新低", "CLI 不可用")
    else:
        try:
            ud = westock.market_updown(args.as_of)
            pth = westock.save_updown(args.as_of, ud)
            h, l = ud["high"], ud["low"]
            print(f"  20 日新高 {h.get('20')} / 新低 {l.get('20')} | "
                  f"250 日新高 {h.get('250')} / 新低 {l.get('250')}")
            print(f"  -> {pth.name}（6 个窗口：{'/'.join(sorted(h, key=int))} 日）")
            tm.mark("全A新高新低", "westock updown")
        except westock.Unavailable as e:
            print(f"  ⚠ 未取到：{e}")
            print("    coverage 里记 missing，闸门与广度不受影响")
            tm.mark("全A新高新低", "失败")
        # 涨跌分布只做交叉校验。上游忽略 --date，回溯历史日时会拿到当日数，
        # 所以只在「当期就是最新已收盘交易日」时取，回看旧日期不碰它。
        if args.as_of == day.resolve(None):
            try:
                cd = westock.changedist()
                westock.save_changedist(args.as_of, cd)
                print(f"  交叉校验（westock 涨跌分布）：涨 {cd['up']} / 跌 {cd['down']} / "
                      f"平 {cd['flat']} / 停 {cd['suspended']}，涨停 {cd['limit_up']}、"
                      f"跌停 {cd['limit_down']}、两市 {cd['amount_yi']} 亿")
            except westock.Unavailable as e:
                print(f"  （交叉校验跳过：{e}）")
        else:
            print("  回溯历史日：跳过涨跌分布交叉校验（上游忽略 --date，会拿到当日数）")

    print("\n[6] 本地 K 线库")
    store = kline.Store(ROOT / "pipeline" / "cache" / "kline.sqlite")
    have = store.stats()["rows"]
    # 交易日历用面板口径：by_date 就是东财给的真实交易日，缺口检测全靠它比对。
    cal = sorted(p["by_date"])
    # 顺序不能反：先补历史、再落当日。当日的复权换算要用「库内最后一根」当锚点
    # （h = P × c0 / PC，PC 是报价昨收），若先写当日，最后就变成了今天自己，锚点失效。
    # ensure_history 允许 as_of 当天缺失，所以先跑它不会触发全量重拉。
    try:
        r = kline.ensure_history(cli, store, all_codes, args.as_of, need=45, calendar=cal)
    except http.EndpointBlocked as e:
        if have == 0:
            print(f"  {e}")
            print("  库为空且建库接口不可用，无法计算 P2，中止。")
            return 3
        print(f"  {e}")
        print(f"  用库内已有 {have} 行继续，P2 覆盖会相应下降")
        r = {"mode": "cache-only", "requested": 0, "filled": 0, "failed": 0}
    w = kline.append_from_quotes(store, q, args.as_of)
    if w.get("skipped"):
        print(f"  ⚠ 报价未入库：{w['skipped']}")
    else:
        tail = "（盘中快照，收盘后重跑会整只修正）" if w.get("provisional") else ""
        print(f"  当日报价入库 {w['written']} 行 @ {w['trade_date']}{tail}")
    if w.get("exdiv"):
        print(f"  检测到 {len(w['exdiv'])} 只除权（原始价/昨收偏离），已按昨收自动换算复权："
              f"{[c for c, _ in w['exdiv'][:5]]}")
    # 修补没成功的话标记还在，说明库内可能仍是盘中价——P2 不能当收盘价用。
    prov = store.get_meta("provisional")
    prov_bad = bool(prov) and prov <= args.as_of and (not cal or prov >= cal[-45])
    if prov_bad:
        print(f"  ⚠ 库内 {prov} 仍是盘中快照且未修正成功，本轮 P2 判不可用")
    tm.mark("K 线库", f"{r['mode']}，请求 {r['requested']} 次")

    print("\n[7] P2 广度")
    p2 = {}
    for c in cand:
        codes = cons.get(c["code"]) or []
        # 报价里带的是「最近一个交易日」，回溯历史日时必须显式告知，否则上涨占比会用错日期
        p2[c["code"]] = (kline.breadth(store, codes, args.as_of, q, calendar=cal,
                                       quote_date=quotes.trade_date(q))
                         if codes else {"valid": 0})
    # 缓存有洞的板块必须 fail-closed：宁可承认「P2 不可用」，也不要用拉伸过的窗口判过。
    # 有效样本 <10 只是同一类问题：2 只成分股的「上涨 100%、新高 50%」是噪音不是广度。
    # score 的 extra 分支与 build_v16 的「无法判定」都按 10 只卡，run 不卡会出现
    # 同一只板块在 score 里 gates=2、在 data_quality 里却是「无法判定」的矛盾（11-27 旅游零售Ⅱ 就是 2 只）。
    gate2 = {k: (not v.get("degraded", False)) and not prov_bad
                and (v.get("valid") or 0) >= 10
                and (v.get("up_ratio") or 0) >= th["p2_up"]
                and (v.get("new_high_ratio") or 0) >= th["p2_new_high"]
             for k, v in p2.items()}
    degrad = {k: v for k, v in p2.items() if v.get("degraded")}
    if degrad:
        print(f"  ⚠ {len(degrad)} 个板块的 K 线窗口有缺口，P2 判不可用（fail-closed）：")
        for k, v in degrad.items():
            nm = next((c["name"] for c in cand if c["code"] == k), k)
            print(f"    {nm}：缺日 {v.get('hole_dates', [])[:5]} 停更 {v.get('stale', [])[:5]}")
    tm.mark("P2 广度", f"{len(cand)} 个板块" + (f"，{len(degrad)} 个退化" if degrad else ""))

    print("\n" + "=" * 62)
    print("三闸门矩阵")
    print("=" * 62)
    print(f"  {'板块':<12}{'P1':>4}{'P2':>4}{'P3':>4}  判定")
    rows_out = []
    for c in cand:
        k = c["code"]
        n = sum([c["p1"], gate2.get(k, False), c["p3"]])
        v2 = p2.get(k, {})
        verdict = "进榜候选" if n >= 2 else "单条，不入榜"
        if v2.get("degraded"):
            verdict = "P2 不可用（K 线有缺口），不入榜"
        p2mark = "!" if v2.get("degraded") else ("✓" if gate2.get(k) else "·")
        print(f"  {c['name']:<12}{'✓' if c['p1'] else '·':>4}"
              f"{p2mark:>4}{'✓' if c['p3'] else '·':>4}  "
              f"{n} 条 | 上涨 {(v2.get('up_ratio') or 0) * 100:.1f}% 新高 {(v2.get('new_high_ratio') or 0) * 100:.1f}% | {verdict}")
        rows_out.append({
            "code": k, "name": c["name"],
            # p2 用三态：样本不足 10 只或有缺口时写 None（无法判定），不写 False。
            # False 意味着「数据够、但没达标」，None 意味着「数据不够、判不了」——
            # 混用会让同一情境在不同板块上给出两种结论（11-27 黑色家电与保险Ⅱ 都只有 9/5 只样本，
            # 一个被写成「未过」、一个被写成「无法判定」）。闸门计数仍按 int(bool(p2)) 计，
            # 两种写法都不通过，不影响 gates。
            "p1": c["p1"], "p2": (None if ((v2.get("valid") or 0) < 10 or v2.get("degraded"))
                                  else gate2.get(k)), "p3": c["p3"], "gates": n,
            "p2_degraded": bool(v2.get("degraded")),
            "p2_holes": v2.get("hole_count", 0),
            "days_top10_20": c["days_top10_20"], "consecutive_top10": c["consecutive_top10"],
            "turnover_share_chg_5": c["chg_5"], "turnover_share_pct_250": c["pct_250"],
            "share_samples": c["samples"],
            "breadth_up_ratio": v2.get("up_ratio"), "new_high_ratio": v2.get("new_high_ratio"),
            "valid": v2.get("valid"),
        })

    passes = [r for r in rows_out if r["gates"] >= 2]
    print(f"\n  过 ≥2 条闸门：{len(passes)} 个" + ("" if passes else " —— 今日无主线"))
    store.close()
    fa = cli.audit()

    out = {
        "as_of": args.as_of,
        "since": args.since,
        "span": p["span"],
        # 面板 pkl 是 run 的中途产物，写盘早于本文件。下游要靠这个指纹判断能否复用，
        # 只比 mtime 大小会把「同一轮」误判成「过期」，白白重拉 128 个板块。
        "panel_pkl": {"mtime": pkl.stat().st_mtime, "bytes": pkl.stat().st_size,
                      "boards": len(p["boards"])},
        "boards_live": len(p["boards"]),
        "boards_stale": p["stale"],
        "market_amount_yi": round((p["market_amount"].get(args.as_of) or 0) / 1e8, 2),
        # 当期 regime 与生效阈值随 run 一起落盘：报告里的每个闸门判定都能回溯到
        # 「当时市场是什么状态、用的是什么标准」，而不是只看到一个布尔值。
        "regime": reg,
        "thresholds": th,
        "gates": rows_out,
        "passes": passes,
        "p2_degraded": [r["name"] for r in rows_out if r["p2_degraded"]],
        "kline_calendar": {"days": len(cal), "first": cal[0] if cal else None,
                           "last": cal[-1] if cal else None},
        "kline_append": w,
        "timing": tm.table(),
        "total_seconds": round(sum(r[1] for r in tm.rows), 2),
        "requests": cli.stats.as_dict(),
        # 取数节奏必须和数字一起落盘：报告里的每个数都源自这轮请求，
        # 「并发多少、摊了多久、有没有被封」不能只靠人肉回忆。
        "fetch_policy": fa["policy"],
        "fetch_audit": fa,
    }
    out[cacheio.META] = cacheio.make_meta(args.as_of, cacheio.RUN_RULE,
                                          {"panel": pkl}, gates=len(rows_out),
                                          regime=reg["regime"])
    dest = ROOT / "pipeline" / "cache" / f"run-{args.as_of}.json"
    cacheio.write_json(dest, out)

    print("\n" + "=" * 62)
    print("耗时")
    print("=" * 62)
    for r in tm.table():
        print(f"  {r['stage']:<12}{r['seconds']:>7.2f}s  {r['note']}")
    print(f"  {'合计':<12}{out['total_seconds']:>7.2f}s")

    print("\n" + "=" * 62)
    print("取数节奏")
    print("=" * 62)
    rq = fa["requests"]
    print(f"  实测跨度 {fa['span_seconds']:>6.1f}s / {rq['ok']} 次请求 / "
          f"{fa['achieved_rps']:.2f} rps / 峰值并发 {fa['peak_inflight']}/{cli.workers}")
    print(f"  下载 {rq['bytes'] / 1024:.0f}KB / 失败 {rq['failed']} / 封禁 {rq['blocked']} / "
          f"重试 {rq['retry']} / 缓存命中 {rq['cache_hit']}")
    print(f"  {'host':<32}{'次数':>5}{'KB':>8}{'平均ms':>8}{'rps':>6}")
    for h, v in fa["per_host"].items():
        print(f"  {h:<32}{v['requests']:>5}{v['kb']:>8.1f}{v['avg_ms']:>8.0f}"
              f"{v['rps_applied']:>6.1f}")
    if fa["slow_events"]:
        print("  自适应降速：" + "；".join(
            f"{e['host']} {e['from']}→{e['to']} rps（{e['why']}）" for e in fa["slow_events"][:4]))
    if fa["violations"]:
        print("  ⚠ 节奏违约：" + "；".join(fa["violations"]))
    else:
        print(f"  ✓ 节奏达标：≤{cli.policy.max_rps} rps、并发 ≤{cli.workers}、"
              f"跨度 ≥{cli.policy.min_span:.0f}s")
    print(f"\n  -> {dest.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
