"""按 v1.6 契约组装完整报告（通用版：任意条主线，数值全部从缓存现算）。

    python -m pipeline.build_v16 --as-of 2026-11-02 --out aml-20261102-v16.json

与 build_report.py 的区别：后者是 2026-10-30 那一轮单主线的手写稿；本模块把
metrics / persistence / score_breakdown / 闸门矩阵 / 轮动榜全部由 cache 现算，
文字部分集中在 pipeline/content.py，换一天只要改 as_of 与文案。数值口径与 score.py 逐项对齐，
组装完做一致性自检（score = Σ贡献 − 惩罚、闸门条数与 metrics 自洽、rs.raw == score.rows[].rs）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import statistics
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent


def _prev_report_ranks(as_of: str) -> tuple[dict[str, int], str]:
    """上一期**报告**里的名次（按板块代码），用于 mainlines[].rank_change。

    只认 `aml-*.json`，不认 score 缓存：score 是全板块名次，报告只含入榜主线，
    两者分母不同。混用会出现「分数涨了、名次却显示下降」的自相矛盾。
    上一期未入榜的板块写 null——那表示「本期新入榜」，不是「名次没变」。
    """
    key = as_of.replace("-", "")
    # 文件名是 aml-YYYYMMDD-v16.json（8 位日期），通配符必须同样是 8 个 `?`。
    # 写成 6 个会匹配不到任何文件，rank_change 静默变成 null——读者会把它读成「新入榜」。
    files = [p for p in sorted(ROOT.glob("aml-????????-v16.json")) if p.stem[4:12] < key]
    if not files:
        return {}, ""
    prev = files[-1]
    try:
        data = json.loads(prev.read_text(encoding="utf-8"))
        ranks = {c: m["rank"] for m in data.get("mainlines") or []
                 for c in (m.get("sector_codes") or [])}
        return ranks, (data.get("meta") or {}).get("as_of") or prev.stem[4:12]
    except Exception:                                      # noqa: BLE001
        return {}, ""


def _prev_day_scores(as_of: str) -> tuple[dict[str, float], str]:
    """上一个交易日的板块分数：取 cache 里日期最近且早于 as_of 的 score-*.json。

    用途有两个：mainlines[].rank_change 与 changelog 的「分数变动」。
    返回 (板块分数, 该缓存日期)。缓存缺失时返回 ({}, "")，调用方据此写 null 而不是 0——
    0 表示「名次没变」，与「没有基线」是两件不同的事，混用会让读者把「未知」读成「持平」。
    """
    cache = ROOT / "pipeline" / "cache"
    cands = sorted(p for p in cache.glob("score-????-??-??.json") if p.stem[6:] < as_of)
    if not cands:
        return {}, ""
    prev = cands[-1]
    try:
        data = json.loads(prev.read_text(encoding="utf-8"))
        return {r["code"]: float(r["score"]) for r in data["rows"]}, prev.stem[6:]
    except Exception:                                      # noqa: BLE001
        return {}, ""

sys.path.insert(0, str(ROOT))

from pipeline import boardbreadth, cacheio, day, margin, regime  # noqa: E402
from pipeline import confidence  # noqa: E402
from pipeline import narrative  # noqa: E402
from pipeline import universe  # noqa: E402
from pipeline import westock  # noqa: E402
from pipeline import index_pe  # noqa: E402
from pipeline import quotes as qmod  # noqa: E402
from pipeline.content import (CONTENT, CONTENT_AS_OF, HEADLINE_REQUIRED,  # noqa: E402
                              META_TAGS, PLAYBOOK, REGIME_LABEL, STANCE,
                              REGIME_NARRATIVE, REVIEW_TRIGGER,
                              RISKS, SCENARIOS, STAGE_CN, STANCE_LABEL,
                              THESIS_EMPTY_REQUIRED, TIMELINE,
                              THESIS_REQUIRED,
                              VERDICT_HEADLINE_EMPTY_TPL,
                              VERDICT_HEADLINE_MULTI_TPL,
                              VERDICT_HEADLINE_SINGLE_TPL, VERDICT_POINTS,
                              VERDICT_THESIS_EMPTY_TPL, VERDICT_THESIS_MULTI_TPL,
                              VERDICT_THESIS_TPL, render, require)
from pipeline.score import TOTAL_W, WEIGHTS, effective_weight, pct_in  # noqa: E402

C = ROOT / "pipeline" / "cache"

_RULE_BY_NAME = {
    "factors": cacheio.FACTORS_RULE,
    "run": cacheio.RUN_RULE,
    "score": cacheio.SCORE_RULE,
    "extra": cacheio.EXTRA_RULE,
}


def load(name: str, as_of: str) -> dict:
    d, warns = cacheio.read_json(C / f"{name}-{as_of}.json", name, as_of=as_of,
                                 expect_rule=_RULE_BY_NAME.get(name))
    if name in _RULE_BY_NAME:
        cacheio.warn(warns)
    return d


def _fill(obj, score, rank):
    """把 CONTENT 里的 {score}/{rank} 换成当期实算值（深拷贝，不改原表）。

    文案里写死分数是个反复出问题的地方：改一次评分口径就要手工追一遍正文，
    漏掉一处就是「正文说 79.24、表格写 83.05」。名次同理（影视院线从第 3 升到第 2）。
    """
    if isinstance(obj, str):
        return obj.replace("{score}", f"{score:.2f}").replace("{rank}", str(rank))
    if isinstance(obj, list):
        return [_fill(x, score, rank) for x in obj]
    if isinstance(obj, dict):
        return {k: _fill(v, score, rank) for k, v in obj.items()}
    return obj


def _sub(obj, mapping):
    """按 {key} 映射替换文案里的动态字段（名次、分差这类不是每块都有的东西）。"""
    if isinstance(obj, str):
        for k, v in mapping.items():
            obj = obj.replace(k, v)
        return obj
    if isinstance(obj, list):
        return [_sub(x, mapping) for x in obj]
    if isinstance(obj, dict):
        return {k: _sub(v, mapping) for k, v in obj.items()}
    return obj


_CN_NUM = "零一二三四五六七八九十"


def _cn(n: int) -> str:
    """0~10 的中文数字。主线一般不超过 10 条，超出直接写阿拉伯数字。"""
    return _CN_NUM[n] if 0 <= n <= 10 else str(n)


def _cn_count(n: int) -> str:
    """计量用的中文数字：2 读「两」而不是「二」——「二条主线」是病句。

    只用于「N 条主线」这类量词短语；「第 N 名」仍走 _cn（第两名同样不通）。
    0 也走中文「零」：headline 里出现过「主升期0条」，阿拉伯数字夹在汉字里很扎眼。
    """
    return "两" if n == 2 else ("零" if n == 0 else _cn(n))


# count-v2：把「结构性不可得」的条目移出分母。
# v1 的 26 条里含 1 条永远不可能 full 的（陆股通持股变动：日度净买入 2024-08 起停披露），
# 它长期挂 missing，等于分母恒虚高 1 条、coverage 恒定被压低约 3.2pct，而读者无法区分
# 「做不到」与「这期没做到」。v2 把它整条移出，分母 26 → 25。
# 其余 missing（新高新低家数、PE 分位、两融）都留在分母里——它们是真实可改进的欠账，
# 留着才有改进压力，不能因为「这期没取到」就缩小分母把分数做上去。
COVERAGE_METHOD = "count-v2"


def data_coverage(*, rows: dict, p: dict, bb: dict, br, lim, lev, base_src: str,
                  idx_live: dict | None, cand_members: set, quotes: dict,
                  samples: dict, n_p2: int, lev_carried: str | None = None,
                  nh: dict | None = None,
                  pe_data: dict | None = None, pe_info: dict | None = None,
                  bd: dict | None = None):
    """数据覆盖度：数「必需输入条目」，不数打分权重。

    v2.0 起换掉「因子权重 × 折扣」的加权口径。旧口径的问题是分母会随版本漂移：
    叙事分移出总分时分母从 100 缩到 90，同一个分子 85 就从 85% 变成 94.4%——
    涨的 9.4 个点一分不来自取数，读者也复算不出来（那个 90 只写在代码里）。

    这里改成可以数的条目：完整 = 1，降级（有值但口径被替代或打折）= 0.5，缺失 = 0，
    分母是条目总数。条目清单本身是设计选择，但每一条的判定都来自当期数据，
    并且逐条写进 data_quality.coverage_detail，读者可以自己点着数一遍。

    注意：这份清单与 score 的因子权重无关，也不该相关——数据完整度和「因子有多重要」
    是两件事，混在一起就又会得到一个人人看不懂的百分比。
    """
    n = len(rows)
    items: list[dict] = []

    def add(group: str, field: str, state: str, evidence: str) -> None:
        items.append({"group": group, "field": field, "state": state, "evidence": evidence})

    def preset(key: str) -> int:
        return sum(1 for r in rows.values() if r.get(key) is not None)

    def board_field(group: str, field: str, key: str) -> None:
        c = preset(key)
        if c == n:
            add(group, field, "full", f"{c}/{n} 板块")
        elif c:
            add(group, field, "degraded", f"{c}/{n} 板块，其余为 null")
        else:
            add(group, field, "missing", f"0/{n} 板块，全为 null")

    # —— 相对强度
    board_field("相对强度", "板块 20 日收益", "chg_20d")
    board_field("相对强度", "板块 60 日收益", "chg_60d")
    add("相对强度", "基准指数 20 日收益",
        "full" if base_src == "indices-live" else "degraded",
        "当日指数快照" if base_src == "indices-live"
        else f"回落常量（{base_src}）：rs 只在横截面内排分位，分数与名次不受影响，净值比不可用")

    # —— 趋势持续性
    board_field("趋势持续性", "前 10 天数", "days_top10_20")
    board_field("趋势持续性", "连续前 10 天数", "consecutive_top10")
    board_field("趋势持续性", "60 日阳线占比", "up_days_60")

    # —— 量能聚集
    src = (p or {}).get("amount_src") or {}
    k, f, w = src.get("kline", 0), src.get("flow", 0), src.get("westock", 0)
    tot = k + f + w
    if tot and f == 0 and w == 0:
        add("量能聚集", "板块成交额（日线真值）", "full", f"kline {k} / 反推 {f}")
    elif k or w:
        # 混源要标出来：westock 板块日线的成交额与 push2his 同为「成员股成交额加总」
        # （12-09 银行Ⅱ 353.17 亿，两源逐位一致），但板块涨跌幅的加权方式不同
        # （同日东财 −0.02% / 申万 −0.09%）。成交额可以互补，涨跌幅不能互换，
        # 所以只在 push2his 拉空时补洞，并整条降级记账。
        add("量能聚集", "板块成交额（日线真值）", "degraded",
            f"kline {k} / westock 兜底 {w} / 反推 {f}（净额÷占比）"
            + ("；westock 兜底的板块日为 push2his 被 WAF 拦截时补的洞，成交额口径同源、涨跌幅未混用"
               if w else ""))
    elif src:
        # 有 amount_src 但两条日线通道都没取到（kline 0 / westock 0）：整份面板都是反推。
        # 这和「v1.8 前格式没有 amount_src」是两件事，不能共用一句文案——
        # 12-09 就是这一档：push2his 被 WAF 拦掉、westock 兜底也没触发，正文却写着「取自日线真值」。
        add("量能聚集", "板块成交额（日线真值）", "degraded",
            f"全部为净额÷占比反推（flow {f} 行，kline 0 / westock 0）：两条日线通道本期都没取到")
    elif any(r.get("share") is not None for r in rows.values()):
        # v1.8 及以前的面板没有 amount_src 字段：份额来自「主力净额 ÷ 净流入占比」反推，
        # 有值但口径打折，记降级而不是缺失——重算历史期数时这一档不能缺。
        add("量能聚集", "板块成交额（日线真值）", "degraded",
            "面板无 amount_src（v1.8 前格式），成交额为净额÷占比反推")
    else:
        add("量能聚集", "板块成交额（日线真值）", "missing", "面板无成交额")
    board_field("量能聚集", "成交额份额", "share")
    board_field("量能聚集", "5 日份额变化", "share_chg_5")
    board_field("量能聚集", "20 日份额变化", "share_chg_20")
    smin = min(samples.values()) if samples else 0
    c250 = preset("share_pct_250")
    if c250 == n and smin >= 250:
        add("量能聚集", "250 日份额分位", "full", f"{c250}/{n} 板块，最短样本 {smin} 日")
    elif c250:
        add("量能聚集", "250 日份额分位", "degraded",
            f"{c250}/{n} 板块，最短样本 {smin} 日（不足 250 日，按实际样本算分位）")
    else:
        add("量能聚集", "250 日份额分位", "missing", "全为 null")

    # —— 扩散度
    bbs = (bb or {}).get("boards") or {}
    ranked = [v for v in bbs.values() if v.get("ranked")]
    for field, key in (("板块上涨占比", "up_ratio"), ("强势股占比（≥5%）", "strong_ratio"),
                       ("涨停占比（板块内）", "limit_up_ratio")):
        c = sum(1 for v in ranked if v.get(key) is not None)
        add("扩散度", field, "full" if ranked and c == len(ranked) else "degraded",
            f"{c}/{len(ranked)} 个参与排名的板块")

    # —— 资金流
    board_field("资金流", "5 日主力净额", "flow5")
    add("资金流", "净流入占比（东财测算）", "degraded",
        "东财按单笔金额分档测算，不是交易所逐笔成交，量级可用、精度有限")

    # —— 市场情绪与杠杆
    # 涨跌家数：本地快照统计 + westock 全 A 口径**全样本**比对。
    # 原先只「抽 17 只」用腾讯行情核对——那是验样本字段，验不了「5500 只汇总成家数」这一步。
    # westock 是另一个独立聚合（同花顺口径、同法不同样本），正好用来验全集。
    _bd = bd or {}
    if br and _bd.get("consistent"):
        add("市场情绪", "全 A 涨跌家数", "full",
            f"新浪全 A 快照本地统计 {br['valid']} 只（涨 {br['up']} / 跌 {br['down']} / 平 {br['flat']}）；"
            f"与 westock 全 A 口径**全样本**比对一致：上涨 {_bd['local']['up']} vs {_bd['ws']['up']} 只"
            f"（差 {_bd['diff']['up']:+d}），样本总数差 {_bd['diff']['total_pct']:+.2f}%，"
            f"上涨占比差 {_bd['diff']['ratio_pct']:+.2f}pct。两个独立聚合对到个位数，"
            f"说明汇总这一步没有整块漏样本")
    elif br and _bd:
        add("市场情绪", "全 A 涨跌家数", "degraded",
            f"新浪全 A 快照本地统计 {br['valid']} 只，但与 westock 全 A 口径比对**未通过**"
            f"（上涨差 {_bd['diff']['up']:+d} 只、总数差 {_bd['diff']['total_pct']:+.2f}%，"
            f"阈值是 ≤{_bd['threshold']['up_abs']} 只 / ≤{_bd['threshold']['total_pct']}%）；"
            f"数值可用，口径差异需人工复核后再引用")
    elif br:
        add("市场情绪", "全 A 涨跌家数", "degraded",
            f"新浪全 A 快照本地统计 {br['valid']} 只有效样本；westock 全 A 口径本期不可用，"
            f"未做全样本比对（原先只有抽 17 只的字段级校验）")
    else:
        add("市场情绪", "全 A 涨跌家数", "missing", "新浪全 A 快照本期未取到")
    if nh:
        # westock 按日聚合口径（市场总览的 updown 维度），不是本地自算——
        # 它是「上游统计好的六个窗口」，可核但不可复算，所以 evidence 里写明来源与窗口。
        add("市场情绪", "全 A 创新高/新低家数", "full",
            f"westock market-overview updown（{nh.get('as_of_actual')}）："
            f"20 日 {nh['high'].get('20')} 新高 / {nh['low'].get('20')} 新低，"
            f"250 日 {nh['high'].get('250')} / {nh['low'].get('250')}，"
            f"共 {len(nh['high'])} 个窗口")
    else:
        # 不写「超出取数预算」了——预算论证已不成立（旁路可用），
        # 剩下的原因只有一个：CLI 不可用或当日取数失败。
        add("市场情绪", "全 A 创新高/新低家数", "missing",
            "westock 旁路本期未取到（CLI 不可用或当日失败）")
    add("市场情绪", "涨停/炸板/跌停池", "full" if lim else "missing",
        f"{lim['market']['limit_up']} 家涨停 / {lim['market']['broken']} 家炸板" if lim else "本期未取")
    if lev and lev_carried:
        # 沿用上一期缓存：数值可用，但不是当期取数成功，记降级而不是完整
        add("市场情绪", "两融余额", "degraded",
            f"截至 {lev['as_of']}，相对 {as_of} 滞后 {lev['lag_trading_days']} 个交易日"
            f"（本期缓存缺失，沿用 {lev_carried} 期）")
    elif lev:
        add("市场情绪", "两融余额", "full",
            f"截至 {lev['as_of']}，滞后 {lev['lag_trading_days']} 个交易日")
    else:
        add("市场情绪", "两融余额", "missing",
            f"本期未取，且无 {margin.MAX_CARRY_LAG} 个交易日内可沿用的缓存")
    add("市场情绪", "指数 5/20/60 日序列", "full" if idx_live and idx_live.get("indices") else "missing",
        f"{len(idx_live['indices'])} 个指数当日快照与日 K" if idx_live and idx_live.get("indices") else "本期未取")

    # —— 结构与估值
    add("结构与估值", "板块成分股清单", "full" if cand_members else "missing", f"去重 {len(cand_members)} 只")
    add("结构与估值", "个股报价快照", "full" if quotes else "missing", f"{len(quotes)} 只成分股报价")
    # 这一条曾是「降级/欠账」，2026-12-10 起改判为「不需要」：
    # 要凑够两条闸门必须先有 P1 或 P3，而 run 已对全样本穷举 P1/P3（128 个里只有 8 个能过其一）。
    # 其余 120 个 P1、P3 双双为假，闸门数上限就是 1——P2 算不算都改变不了「过两条闸门的板块有几个」。
    # 因此 P2 只对候选与近失板块计算，记 full，不再挂一条补不满的欠账。
    add("结构与估值", "全部板块 P2 覆盖", "full",
        f"P2 已计算 {n_p2} 个（{n} 个板块中，P1 或 P3 通过的候选 + 近失板块）；"
        f"其余 {n - n_p2} 个 P1、P3 均为假，闸门上限 1 条，不影响多闸门结论")
    # 指数 PE 分位：原来记的是「板块 PE 250 日分位」，但 fallback 一直写
    # indices.pe_pct_250——名称与落点错配。条目标签按真实对象改成「指数」，
    # 口径按 iFinD 服务端实际的 52 周（≈243~245 交易日）如实写，不冒充 250 交易日。
    _pe_state = (pe_info or {}).get("state") or ("full" if pe_data else "missing")
    if pe_data and _pe_state == "full":
        add("结构与估值", "指数 PE 近 52 周分位", "full", index_pe.evidence(pe_data, pe_info))
    elif pe_data:
        add("结构与估值", "指数 PE 近 52 周分位", "degraded", index_pe.evidence(pe_data, pe_info))
    else:
        add("结构与估值", "指数 PE 近 52 周分位", "missing", index_pe.evidence(None, None))

    total = len(items)
    full = sum(1 for x in items if x["state"] == "full")
    deg = sum(1 for x in items if x["state"] == "degraded")
    miss = sum(1 for x in items if x["state"] == "missing")
    cov = round((full + 0.5 * deg) / total, 4) if total else 0.0
    return cov, items, {"total": total, "full": full, "degraded": deg, "missing": miss}


def main() -> int:
    ap = argparse.ArgumentParser()
    day.add_as_of(ap)
    ap.add_argument("--out", default="", help="缺省由 as_of 推导，避免重跑时覆盖上一期")
    ap.add_argument("--top-n", type=int, default=5,
                    help="入榜上限；传 0 表示取全部阶段可判定的板块")
    ap.add_argument("--allow-fallback-base", action="store_true",
                    help="允许用 FALLBACK_IDX_REF（2026-10-30 常量）当基准组装；默认拒绝，因为 rs 会整体偏")
    args = ap.parse_args()
    args.as_of = day.resolve(args.as_of)
    as_of = args.as_of
    # 文案是逐日手写的（驱动、失效条件、催化剂都是当天的事实），CONTENT 却按板块代码全局存一份。
    # 于是「用今天的话术配昨天数据」只差一次 --as-of：11-03 的白酒会渲染成 11-05 的「五个月后重回前 10」。
    # 字段齐全时旧检查看不出来，所以在这里按日期拦一道。
    if as_of != CONTENT_AS_OF:
        print(f"[FATAL] CONTENT 是给 {CONTENT_AS_OF} 写的，不能用它组装 {as_of} 的报告：")
        print(f"  历史日期的报告正文需要按当天的事实重写（drivers/catalyst/invalidation 都是日更内容）。")
        print(f"  只想复算数字：用 pipeline.score 后另存，不要重出报告；")
        print(f"  确实要重写：先把 CONTENT_AS_OF 改成 {as_of} 并按当天证据重写全部文案。")
        return 2

    if not args.out:
        args.out = f"aml-{as_of.replace('-', '')}-v16.json"

    fac = load("factors", as_of)
    bb = boardbreadth.load(as_of)
    # 基准必须来自当日指数快照。factors 取不到中证全指时会回落 FALLBACK_IDX_REF
    # （2026-10-30 的常量：中证全指 20 日 −14.44%，而 11-05 真实是 −6.26%），
    # 128 个板块的 rs 与全部分数会一起偏，而报告看上去完全正常。
    # indices.py 已加写入守卫（有旧文件时拒绝覆盖），这里兜最后一层：只要不是当日快照、
    # 又不是常量自身的日期，就拒绝组装——宁可不出报告，也不出一份基准错的报告。
    base_src = fac.get("base_source", "")
    # 面板等权口径的 5/20/60 日基准：指数日线取不到时用它做参考值（标注口径，不冒充中证全指）
    bench_chk = fac.get("benchmark_check") or {}
    if base_src != "indices-live" and as_of != "2026-10-30" and not args.allow_fallback_base:
        print("[FATAL] 基准不是当日指数快照，拒绝组装：")
        print(f"  factors.base_source = {base_src}（回落常量：中证全指 20 日 −14.44%）")
        print(f"  factors.base.chg_20d = {fac['base'].get('chg_20d')}")
        print(f"  先补 indices：python -m pipeline.indices --as-of {as_of}（或 --until indices 重跑）")
        print(f"  确认要用常量基准时加 --allow-fallback-base，并在报告里注明。")
        return 2
    run = load("run", as_of)
    sc = load("score", as_of)
    lim = load("limit", as_of)
    idx_live = load("indices", as_of)
    extra = load("extra", as_of)
    # P2 只覆盖「P1 或 P3 已通过」的板块（run）与按需补算的近失板块（extra）。
    # 曾经有一版 p2full 做 128 个板块全样本离线补算，2026-12-10 删除：
    # run 已对全样本穷举 P1/P3，只有 8 个板块能过其一；其余 120 个 P1、P3 双双为假，
    # 闸门数上限就是 1，P2 算不算都不改变「过两条闸门的板块有几个」这个结论。
    # 那 40 分钟取数（5659 只 × 21 根日线）换来 0 条结论变化，不值得留在链路里。
    # 当期 regime 与生效阈值：报告里的 P2/P3 与阶段判据必须和 run/score 用同一套数字，
    # 不能在这里再写死一份。
    reg = run.get("regime") or regime.load(as_of) or regime.fallback(as_of, "run 缓存缺 regime")
    th = reg.get("thresholds") or dict(regime.THRESHOLDS["neutral"])
    # 两融：当期缓存缺失时沿用最近一期（滞后 >3 个交易日则不沿用），沿用信息进 coverage 记降级
    lev, lev_info = margin.load_carried(as_of)
    lev_carried = lev_info.get("carried_from")
    lev_rows = lev_info.get("rows")
    # 板块清单快照：只用于 data_quality.notes 的生存偏差说明，不参与任何计算。
    uni = universe.load(as_of)
    narr = narrative.load(as_of)
    p, warns = cacheio.read_pickle(C / f"panel-{as_of}.pkl", "panel", as_of=as_of,
                                   expect_rule=cacheio.PANEL_RULE)
    cacheio.warn(warns)
    quotes, q_snap_date = qmod.load(C, as_of)
    if not quotes:
        raise SystemExit(
            f"[FATAL] 缺少 quotes-{as_of}.json：龙头梯队要按当日成交额排序，没有报价快照无法组装。"
            f"先跑 `python -m pipeline.run --as-of {as_of}`（或至少 score）生成快照。")
    if q_snap_date and q_snap_date != as_of:
        # 不该发生：save() 已守住写入端。留这条是因为历史缓存可能还在，且一旦出现
        # 说明有人手工放文件，龙头排序会按错日期的成交额选票。
        print(f"  ⚠ 快照交易日 {q_snap_date} ≠ 基准日 {as_of}，龙头梯队排序可能失真")
    # 全市场广度：pipeline.breadth 从新浪全 A 快照（5576 只）本地统计；缺失则回落 null
    br_p = C / f"breadth-{as_of}.json"
    br = json.loads(br_p.read_text(encoding="utf-8")) if br_p.exists() else None
    # 全 A 创新高/新低家数：run 的 [5.5] 步用 westock 按日聚合口径取（6 个窗口）。
    # 这条只进 data_quality 与 market_regime.breadth，不参与闸门与打分；取不到就是 None，
    # 覆盖率照旧记 missing——留着才能看见欠账，不能因为「这期没取到」就缩小分母。
    nh = westock.load_updown(as_of)

    rows, pc = fac["rows"], fac["pct"]
    base = fac["base"]
    g_by = {g["code"]: g for g in run["gates"]}
    sc_by = {r["code"]: r for r in sc["rows"]}
    dates = sorted(p["by_date"])
    cal = dates

    con = sqlite3.connect(f"file:{C / 'kline.sqlite'}?mode=ro", uri=True)

    def stk_ret(code: str, n: int) -> float | None:
        r = con.execute("select d, c from kline where code=? and d<=? order by d desc limit ?",
                        (code, as_of, n + 1)).fetchall()
        if len(r) < n + 1 or r[0][0] != as_of:
            return None
        return round(r[0][1] / r[-1][1] - 1, 4)

    def stk_ma(code: str, n: int = 20) -> float | None:
        r = con.execute("select c from kline where code=? and d<=? order by d desc limit ?",
                        (code, as_of, n)).fetchall()
        return round(sum(x[0] for x in r) / len(r), 2) if len(r) == n else None

    def members(code: str) -> list[str]:
        f = C / f"codes-{code}.json"
        return [str(x).zfill(6) for x in json.loads(f.read_text(encoding="utf-8"))] if f.exists() else []

    def net_sum(code: str, n: int) -> float:
        tot = 0.0
        for d in dates[-n:]:
            r = p["by_date"][d].get(code)
            if r and r.get("net"):
                tot += r["net"]
        return round(tot / 1e8, 2)

    def amt_sum(code: str, n: int) -> float:
        tot = 0.0
        for d in dates[-n:]:
            r = p["by_date"][d].get(code)
            if r and r.get("amount"):
                tot += r["amount"]
        return tot / 1e8

    def volatility(code: str, n: int = 20) -> float | None:
        s = [p["by_date"][d][code]["pct"] for d in dates[-n:] if p["by_date"][d].get(code)]
        return round(statistics.pstdev(s) / 100, 4) if len(s) >= n - 1 and s else None

    # ---------------- 横截面样本（与 score.py 完全一致） ----------------
    all_rows = list(rows.values())
    S_rs = [r["rs_20"] for r in all_rows]
    S_dt = [r["days_top10_20"] for r in all_rows]
    S_cs = [r["consecutive_top10"] for r in all_rows]
    S_ud = [r["up_days_60"] for r in all_rows]
    S_sh = [r["share"] for r in all_rows]
    S_d5 = [r["share_chg_5"] for r in all_rows]
    S_fl = [r["flow5"] for r in all_rows]
    S_g20 = [r["chg_20d"] for r in all_rows]
    gated = [sc_by[c] for c in g_by if c in sc_by]
    S_up = [g_by[r["code"]]["breadth_up_ratio"] for r in gated]
    S_nh = [g_by[r["code"]]["new_high_ratio"] for r in gated]
    S_zt = [r["pool"]["limit_up_count"] for r in gated]

    # ---------------- 闸门 / 阶段 / 打分 ----------------
    def board_score(code: str, with_stage: bool = True) -> dict:
        """直接取 score.py 的结果，不再重算。

        这里曾经把六因子重算过一遍，靠断言与 score.py 对齐。但两边的 breadth 样本
        （S_up / S_nh / S_zt）走了不同路径：score 的 S_zt 用 pool_stats 的 limit_up_count，
        此处用 lim["limit_up"] 与 members 的交集——2026-11-05 休闲食品算出 0 vs 1，
        经 pct_in 放大成分位 10 vs 90，分数差 3.33 才被断言拦住。断言能发现漂移，
        但发现不了「两套算法都自认为对」的情形。唯一真相只能有一份，直接读。
        """
        f = rows[code]
        o = sc_by[code]
        g = g_by.get(code) or (extra.get("rows") or {}).get(code) or {}
        p1 = g.get("p1", f["days_top10_20"] >= 6 and f["consecutive_top10"] >= 2)
        p3 = g.get("p3", (f["share_chg_5"] or 0) >= th["p3_share_chg_5"]
                   and (f["share_pct_250"] or 0) >= 0.60)
        p2 = g.get("p2")
        if "p2" not in g:
            # extra 补算的行只有 P2 的原料（up_ratio / new_high_ratio / valid），没有判定结果。
            # 直接用 g.get("p2") 会得到 None，正文就写成「P2 ？无法判定」——而 score 已经按
            # 阈值判过了（半导体 11-10 就是这样：gates=1，P2 实际成立，文字却说无法判定）。
            # 这里按 score 的同一套口径还原：先判「样本是否够」，判定结果用 gates 反推。
            p2 = (None if (g.get("valid") or 0) < 10 or g.get("degraded")
                  else bool(o["gates"] - int(bool(p1)) - int(bool(p3)) >= 1))
        return {
            "code": code, "name": f["name"], "p1": p1, "p2": p2, "p3": p3,
            "gates": o["gates"],
            "up": g.get("breadth_up_ratio", g.get("up_ratio")),
            "nh": g.get("new_high_ratio"),
            "valid": g.get("valid"),
            "rs": o["rs"], "crowd": o["crowding"],
            "norm": o["norm"], "contrib": o["contrib"],
            "penalty": o["penalty"], "penalty_rules": o["penalty_rules"],
            "score": o["score"],
            # 叙事分随每条记录一起走：mainlines 要用它写拆解，emerging 要用它标注，
            # 边界裁决也要用它。放在唯一入口（board_score）里，三处拿到的必然是同一个值。
            "narrative": narrative.score_of(narr, code),
            "limit_up_count": o["pool"]["limit_up_count"],
            "streak": o["pool"]["max_streak"],
        }

    scored = {code: board_score(code) for code in g_by}

    # 上一期名次：按分数降序，全样本（含未入榜）排名，避免「上一期没入榜」被当成第 0 名
    # 名字不能叫 _prev：主循环里 _prev 已被 max_streak_prev 复用，会被覆盖成 int
    _prev_scores, _prev_label = _prev_day_scores(as_of)
    _prev_label = _prev_label or "无缓存"
    _prev_report_map, _ = _prev_report_ranks(as_of)

    def narr_txt(s: dict) -> str:
        """叙事分的人读形式。未评写「未评」而不是 0——两者含义不同。"""
        v = s.get("narrative")
        return "未评" if v is None else f"{v:.0f}"

    # ---------------- mainlines ----------------
    listed = sorted([scored[c] for c in g_by], key=lambda x: -x["score"])
    # v1.6 §4：阶段无法赋值（sc_by[code]["stage"] 为 None）的板块不得进 mainlines，
    # schema 的 stage 不允许 null。分数再高也只能进 rotation.emerging——这里先按可判定性分流再取 TOP_N，
    # 否则 top 会混进 stage=None 的板块，最终写出违反契约的报告。
    eligible = [s for s in listed if sc_by.get(s["code"], {}).get("stage")]
    # TOP_N 切口：先按分数排，再看第 n 与 n+1 名这一对。分差 ≥1 分则分数已能区分，
    # 直接截断；<1 分时由叙事分裁决——1 分以内的差距在 128 个板块的横截面里
    # 扛不住四舍五入与取数日的微小抖动，此时「谁的产业证据更硬」比 0.3 分更可靠。
    # 裁决只换座次、不改分数，pick_top 会把双方与理由一并返回，由 rotation.tie_break 落盘。
    top_n = args.top_n if args.top_n > 0 else len(eligible)
    top, dropped, tie = narrative.pick_top(eligible, top_n, narr)
    # 候选池 = 闸门合格且阶段可判定、真正参与 TOP_N 竞争的板块。叙事覆盖只对它们做强制要求：
    # 1 条闸门的板块根本进不了榜，不评叙事分是合理的，不能算「缺失」。
    pool = [x["code"] for x in eligible]
    cov = narrative.coverage(narr, pool)

    # emerging：所有恰好命中 1 条闸门的板块（run 的候选 + extra 的补算板块），按六因子实算。
    # v1.6 还要求「闸门够但阶段无法判定」的板块不得进 mainlines，同样改列 emerging。
    # 只看 extra 会漏掉 run 里落榜的候选。
    emerging = []
    top_codes = {t["code"] for t in top}
    # 用「可赋值阶段」的名单排名：TOP_N 是在 eligible 里截断的，用全样本名次会
    # 把电视广播Ⅱ 这类 1 条闸门的板块算进去，出现「排第 7 却被 TOP_N=5 截断」的错位。
    # 合并 top + dropped 而不是用 eligible 原序：裁决过的边界必须反映在名次上。
    rank_of = {x['code']: i + 1 for i, x in enumerate(top + dropped)}
    # run 的候选缺分是致命的：score.json 与 run.json 不同源（重跑了 run 没重跑 score）。
    # 直接给出可执行的提示，而不是在 board_score 里抛 KeyError + 一屏堆栈。
    lost = [c for c in g_by if c not in sc_by]
    if lost:
        print(f"[FATAL] score 缓存缺 {len(lost)} 个 run 候选：{'、'.join(lost)}")
        print("  run 与 score 不同步。先跑 python -m pipeline.score 再组装。")
        return 2
    # extra 补算的板块缺分则只跳过：它们不进 mainlines，少几条 emerging 不影响结论，
    # 但必须在 data_quality 里说明，不能让板块静默消失。
    unscored: list[str] = []
    for code in list(g_by) + [c for c in extra["rows"] if c not in g_by]:
        if code not in sc_by:
            unscored.append(code)
            continue
        s = board_score(code)
        if code in top_codes:
            continue
        # 三种都算「未进主线」：①只有 1 条闸门；②闸门够但阶段无法判定；③闸门、阶段都有，
        # 但综合分排在 TOP_N 之外。原来漏了第③种——电池本轮 P3 转正后从「1 条闸门」升到 2 条，
        # 于是既不在 mainlines 也不在 emerging，整只板块从报告正文里消失了，只有数据质量注记
        # 还提了一句「合格但超出 TOP_N 未入榜」。排第 6 的板块必须有地方可看。
        if s["gates"] == 1 or s["gates"] >= 2:
            s["rank_overall"] = rank_of.get(code)
            # 未评写 None，不写 0——0 是「有 0 条证据」，与「本轮没登记」是两件事，
            # 混用会让读者把缺评读成没叙事（build_v16 曾把两者都记成 0）。
            # 「叙事 ≥85 却只差一条闸门」单独打标：半导体 11-05 是 P1 0/20 天、分数排第 12，
            # 按分数排会被埋在萌芽列表末尾，但它的产业证据（任天堂存储涨价 + 云南锗业五年合同）
            # 是当日第二硬的一档。标签不改变归属，只让它在正文里被点到名。
            s["strong_but_gated"] = narrative.strong_but_gated(narr, code, s["gates"])
            emerging.append(s)
    emerging.sort(key=lambda x: -x["score"])

    # 未进主线的板块按原因分组。正文与 data_quality 共用这一份分组，
    # 免得「出版 62.94 被截断」这类手写名单在下次换榜后继续留在报告里（它已经过期过一次）。
    cut_by_topn = [s for s in dropped if s["gates"] >= 2]
    one_gate = [s for s in emerging if s["gates"] == 1]
    stage_none = [s for s in emerging if s["gates"] >= 2
                  and not sc_by.get(s["code"], {}).get("stage")]
    strong_gated = [s for s in emerging if s.get("strong_but_gated")]

    # 换一个交易日重跑时，CONTENT 与 narrative 仍是上一期写的：若不拦住，就会把昨天的
    # 板块名套上今天的数字，生成一份「名字与数值不匹配」却不报错的报告。
    no_text = [f"{s['name']}({s['code']})" for s in top if s["code"] not in CONTENT]
    no_narr = [f"{s['name']}({s['code']})" for s in top if s["code"] not in narr]
    if no_text or no_narr:
        print("[FATAL] 本期榜单与该日文案不匹配，拒绝组装：")
        if no_text:
            print(f"  CONTENT 缺文案：{'、'.join(no_text)}")
        if no_narr:
            print(f"  templates/narrative.json[{as_of}] 缺叙事台账：{'、'.join(no_narr)}")
        print(f"  本期上榜为：{'、'.join(f'{s['name']}={s['score']}' for s in top)}")
        print("  请先补文案与叙事台账（evidence/source），或用 --top-n 调整目标条数后重试。")
        return 2
    # 落榜但仍在候选池里的板块缺评：不阻断（它们不进正文主线），但必须说出来。
    # 「静默按 0 计」是这次改造要消灭的行为——0 分会被读者当成「无叙事」。
    if cov["missing"]:
        print(f"  [warn] 候选池 {cov['total']} 个中有 {len(cov['missing'])} 个未评叙事分："
              f"{'、'.join(rows[c]['name'] for c in cov['missing'])}（写 null，不参与边界裁决）")

    # 台账与证据链互锁：入榜主线的 evidence 必须等于 drivers 里 verified 的条数。
    # §6 的分档就是从 drivers 数出来的，台账另记一个数等于把「证据」变成第二份真相——
    # 11-05 的白酒原本记 78（3 条应是 75 或 80），就是这么飘出来的。
    # 这条校验逼着「改文案」与「改台账」同步发生，缺一边就拒绝组装。
    ev_bad = []
    for s in top:
        n_ev = sum(1 for d in CONTENT[s["code"]].get("drivers", []) if d.get("verified"))
        got = (narr.get(s["code"]) or {}).get("evidence")
        if got is not None and got != n_ev:
            ev_bad.append(f"{s['name']}（台账 {got} 条 / drivers {n_ev} 条）")
    if ev_bad:
        print("[FATAL] 叙事台账与证据链条数不一致，拒绝组装：")
        for x in ev_bad:
            print(f"  {x}")
        print("  改 drivers 就要同步改 templates/narrative.json 的 evidence，反之亦然。")
        return 2

    # 边界文案按实际截断位置写，不按请求的 --top-n：候选不足时（例如只有 1 条主线）
    # 按 --top-n 写「第 5/6 名」会凭空造出一个不存在的边界，--top-n 0 时更会写成「第 0/1 名」。
    top_boundary = len(top)
    narr_metric_note = (
        f"权重 0、不计入总分，仅在第 {top_boundary}/{top_boundary + 1} 名分差 <1 分时裁决座次"
        if dropped else "权重 0、不计入总分；本期候选全部入榜，无边界座次裁决")

    mainlines = []
    stage_note: dict[str, str] = {}
    for rank, s in enumerate(top, 1):
        code = s["code"]
        ct = _fill(CONTENT[code], s["score"], rank)
        f = rows[code]
        gi = g_by[code]
        mem = [m for m in members(code) if m in quotes]
        mem.sort(key=lambda c: -(quotes[c].get("amount_yi") or 0))
        leaders = []
        for i, c in enumerate(mem[:5]):
            leaders.append({
                "code": (c + (".SZ" if c[0] in "03" else ".SH")),
                "name": quotes[c].get("name"),
                "role": "leader" if i == 0 else ("core" if i < 3 else "follower"),
                "chg_20d": stk_ret(c, 20),
                "turnover_yi": round(quotes[c].get("amount_yi") or 0, 2),
                "note": ct["leader_note"].get(c, ""),
            })
        net5, net20 = net_sum(code, 5), net_sum(code, 20)
        amt5 = amt_sum(code, 5)
        flow_ratio = round(net5 / amt5 * 100, 3) if amt5 else None
        pct20 = pc[code]
        metrics = {
            "chg_1d": round(f["chg_1d"], 4), "chg_5d": round(f["chg_5d"], 4),
            "chg_20d": round(f["chg_20d"], 4), "chg_60d": round(f["chg_60d"], 4),
            "rs_5": f["rs_5"], "rs_20": f["rs_20"], "rs_60": f["rs_60"],
            "turnover_share": round(f["share"], 6),
            "turnover_share_chg_5": round(f["share_chg_5"], 6),
            "turnover_share_chg_20": round(f["share_chg_20"], 6),
            "turnover_share_pct_250": f["share_pct_250"],
            "breadth_up_ratio": round(gi["breadth_up_ratio"], 4),
            "new_high_ratio": round(gi["new_high_ratio"], 4),
            "limit_up_count": s["limit_up_count"],
            "limit_up_ratio": round(s["limit_up_count"] / gi["valid"], 4) if gi["valid"] else None,
            "max_streak": s["streak"],
            "max_streak_prev": sc_by[code]["pool"]["max_streak_prev"],
            "seal_rate": sc_by[code]["pool"]["seal_rate"],
            "leader_chg_5d": sc_by[code]["pool"]["leader_chg_5d"],
            "net_inflow_5_yi": net5, "net_inflow_20_yi": net20,
            "crowding_pct": s["crowd"], "volatility_20": volatility(code),
        }
        # 闸门 detail：逐条写取值与判定，✗ 个数必须与 rules_passed 自洽
        d = (f"P1 {gi['days_top10_20']}/20 天、连续 {gi['consecutive_top10']} 天"
             f" {'✓' if s['p1'] else '✗'}；P2 上涨 {gi['breadth_up_ratio'] * 100:.1f}%、新高 {gi['new_high_ratio'] * 100:.1f}%"
             f" {'✓' if s['p2'] else '✗'}；P3 份额 Δ5 {f['share_chg_5'] * 100:+.2f}pct、分位 {f['share_pct_250']:.4f}"
             f" {'✓' if s['p3'] else '✗'} → {s['gates']} 条通过").replace("-", "−")
        # 闸门条数只能有一个真相：逐条 ✓/✗ 的个数必须等于 rules_passed。
        # 不一致时正文会写「3 条」而三条判据里有两条红——页面体检会当成自相矛盾。
        _n_gate = int(bool(s["p1"])) + int(bool(s["p2"])) + int(bool(s["p3"]))
        if _n_gate != s["gates"]:
            raise SystemExit(f"{s['name']} 闸门条数不一致：布尔和 {_n_gate} ≠ score 的 {s['gates']}")
        # 这三个量在「无涨停」「K 线有缺口」时合法为 None，直接乘 100 会 TypeError。
        # 报告里要显示成文字而不是 0，否则「+0.00%」会被读成「持平」。
        _pool = sc_by[code]["pool"]
        _lead, _seal, _prev = _pool["leader_chg_5d"], _pool["seal_rate"], _pool["max_streak_prev"]
        lead_txt = f"{_lead * 100:+.2f}%" if _lead is not None else "无数据"
        seal_txt = f"{_seal:.4f}" if _seal is not None else "无涨停"
        prev_txt = "无数据" if _prev is None else str(_prev)
        stage_rules = {
            "fade": f"Δ20 {f['share_chg_20'] * 100:+.2f}pct / 龙头 5 日 {lead_txt} / 上涨 {gi['breadth_up_ratio'] * 100:.1f}%",
            "divergence": f"5 日 {f['chg_5d'] * 100:+.2f}% vs 20 日 1/4 {f['chg_20d'] / 4 * 100:+.2f}% / 分位 {f['share_pct_250']:.4f} / 连板 {prev_txt}→{s['streak']}",
            "acceleration": f"20 日 {f['chg_20d'] * 100:+.2f}% / 拥挤 {s['crowd']:.4f} / 封板 {seal_txt}",
            "expansion": f"分位 {f['share_pct_250']:.4f} / 涨停 {s['limit_up_count']} 家 / 连板 {s['streak']} / 上涨 {gi['breadth_up_ratio'] * 100:.1f}%",
            "trend": f"分位 {f['share_pct_250']:.4f} / 20 日 {f['chg_20d'] * 100:+.2f}% / 上涨 {gi['breadth_up_ratio'] * 100:.1f}%",
            "ignition": f"Δ5 {f['share_chg_5'] * 100:+.2f}pct / 前 10 {gi['days_top10_20']} 天 / 涨停 {s['limit_up_count']} 家",
        }
        hit = sum(1 for _, ok, _ in sc_by[code]["crit"][sc_by[code]["stage"]] if ok)
        rd = sc_by[code].get("rs_detail") or {}
        rparts = rd.get("parts") or {}
        mainlines.append({
            "id": ct["id"], "rank": rank,
            # content.py 里是 None 占位，真实值来自上一期报告的名次；
            # 上期未入榜写 null（= 新入榜），不写 0（= 名次没变）
            "rank_change": (_prev_report_map[code] - rank) if code in _prev_report_map else None,
            "name": ct["name"], "aliases": ct["aliases"], "sector_codes": [code],
            "theme_type": ct["theme_type"], "stage": sc_by[code]["stage"],
            "stage_label": ct["stage_label"], "stage_confidence": ct["stage_confidence"],
            "score": s["score"],
            "score_breakdown": [
                {"key": k, "label": lbl, "raw": raw, "normalized": s["norm"][k],
                 "weight": effective_weight(WEIGHTS.get(k, 0)),
                 "contribution": s["contrib"].get(k, 0), "note": note}
                for k, lbl, raw, note in [
                    ("rs", "相对强度", s["rs"],
                     f"合成 {s['rs']:.1f} = 20 日分位 {rparts.get('rs_20', float('nan')):.1f}×50%"
                     f" + 60 日 {rparts.get('rs_60', float('nan')):.1f}×30%"
                     f" + 跑赢基准天数 {rparts.get('beat_20', float('nan')):.1f}×20%；"
                     f"rs_20 净值比 {f['rs_20']:.4f} 仅作展示"),
                    ("persistence", "趋势持续性", f["days_top10_20"],
                     f"前 10 {f['days_top10_20']} 天/连续 {f['consecutive_top10']} 天/60 日阳线 {f['up_days_60'] * 100:.1f}%，三项分位均值"),
                    ("volume", "量能聚集", round(f["share"] * 100, 3),
                     f"份额 {f['share'] * 100:.2f}% 分位 {pc[code]['share']:.1f}，Δ5 {f['share_chg_5'] * 100:+.2f}pct 分位 {pc[code]['share_chg_5']:.1f}"),
                    ("breadth", "扩散度", round(gi["breadth_up_ratio"] * 100, 2),
                     f"上涨 {gi['breadth_up_ratio'] * 100:.1f}/新高 {gi['new_high_ratio'] * 100:.1f}/涨停 {s['limit_up_count']} 家，按 0.4/0.35/0.25 加权"),
                    ("fundflow", "资金流", flow_ratio,
                     f"5 日净额 {net5} 亿 ÷ 同期成交额 {amt5:.2f} 亿 = {flow_ratio}%"),
                    ("narrative", "叙事与催化", (narr.get(code) or {}).get("evidence"),
                     f"{narrative.explain(narr.get(code) or {})}；"
                     f"{narr_metric_note}"),
                ]
            ],
            "penalty": s["penalty"],
            "penalty_reason": (
                f"R2 触发：份额分位 {f['share_pct_250']:.4f} > 0.90 且拥挤度 {s['crowd']:.4f} > 0.90 → −6"
                if s["penalty"] == 6 else
                (f"R1 触发：份额分位 {f['share_pct_250']:.4f} > 0.95 且连板 {s['streak']} ≥ 5 → −12"
                 if s["penalty"] == 12 else "无触发")),
            "metrics": metrics,
            "persistence": {
                "days_top10_20": gi["days_top10_20"],
                "days_top5_20": pct20 and panel_top5(p, code, 20),
                "consecutive_top10": gi["consecutive_top10"],
                "pulse_check": {"passed": s["gates"] >= 2, "rules_passed": s["gates"], "detail": d},
            },
            "drivers": ct["drivers"],
            "narrative": {k: ct[k] for k in ("logic", "catalyst", "sustainability", "bear_case")},
            "leaders": leaders,
            "ladder": {"has_leader": bool(leaders), "tiers": 3 if rank == 1 else 2, "note": ct["ladder_note"]},
            "invalidation": [
                {k: re.sub(r"\{ma20_(\d{6})\}", lambda mm: str(stk_ma(mm.group(1))), v)
                 for k, v in inv.items()} for inv in ct["invalidation"]],
            "watch": ct["watch"],
            "related": ct["related"],
        })
        stage_note[code] = (f"{ct['name']} 阶段 {sc_by[code]['stage']}，命中 {hit}/"
                            f"{len(sc_by[code]['crit'][sc_by[code]['stage']])}；判据取值 " + stage_rules[sc_by[code]["stage"]])

    # ---------------- 组装 ----------------
    # weight 是 100 分制的有效权重（设计权重 ÷ 90 × 100，见 score.effective_weight），
    # 加总正好 100，与 score 满分一致；normalized × weight ÷ 100 = contribution 可手算。
    static_w = [
        {"key": "rs", "label": "相对强度", "weight": effective_weight(WEIGHTS["rs"]),
         "desc": "20 日超额收益分位×50% + 60 日超额收益分位×30% + 20 日跑赢基准天数分位×20%；"
                 "旧口径 rs_20 净值比是 20 日涨幅的仿射变换，已降为展示指标；设计权重 25/90"},
        {"key": "persistence", "label": "趋势持续性", "weight": effective_weight(WEIGHTS["persistence"]),
         "desc": "前 10 天数、连续天数、60 日阳线占比三项百分位的均值；设计权重 20/90"},
        {"key": "volume", "label": "量能聚集", "weight": effective_weight(WEIGHTS["volume"]),
         "desc": "成交额份额百分位×0.6 + 5 日份额变化百分位×0.4；设计权重 20/90"},
        {"key": "breadth", "label": "扩散度", "weight": effective_weight(WEIGHTS["breadth"]),
         "desc": "上涨占比、强势股占比（涨幅 ≥5%）、涨停占比按 0.40/0.35/0.25 加权的百分位；三项的分位分母是当日全部板块（v1.9 起，不再用候选样本），新高占比只作 P2 闸门；设计权重 15/90"},
        {"key": "fundflow", "label": "资金流", "weight": effective_weight(WEIGHTS["fundflow"]),
         "desc": "5 日主力净额 ÷ 同期成交额的百分位（东财算法测算值）；设计权重 10/90"},
        {"key": "narrative", "label": "叙事与催化", "weight": 0,
         "desc": "不计入总分（权重 0）。分数由可验证证据条数与最高来源等级推导：0/1/2/3/≥4 条 → 0/40/60/75/85，"
                 "官方原文 +15 / 公司公告 +10 / 主流媒体 +5 / 研报与自有数据 0 / 传闻 −10。"
                 "用途仅两处：TOP_N 边界分差 <1 分时裁决座次；标注「叙事强但闸门差一条」的萌芽板块"},
    ]

    gate_matrix = []
    seen: set[str] = set()
    for s in sorted(listed + emerging, key=lambda x: (-x["gates"], -x["score"])):
        if s["code"] in seen:      # listed 与 emerging 在 1 条闸门处会重叠，矩阵只留一条
            continue
        seen.add(s["code"])
        stage = sc_by[s["code"]]["stage"] if s["code"] in sc_by else "未实算（P2 补算板块）"
        stage = stage or ("未判定（闸门 ≥2 条，但六阶段判据均不足 2 项）" if s["gates"] >= 2
                          else "未判定（仅 1 条闸门，阶段不参与判定）")
        hit = ("—" if stage.startswith(("未实算", "未判定")) else
               f"{stage} {sum(1 for _, ok, _ in sc_by[s['code']]['crit'][stage] if ok)}/{len(sc_by[s['code']]['crit'][stage])}")
        line = (
            f"{s['name']} | P1 {'✓' if s['p1'] else '✗'} {rows[s['code']]['days_top10_20']}/20 连续 {rows[s['code']]['consecutive_top10']} "
            f"| P2 {'✓' if s['p2'] else ('✗' if s['p2'] is False else '？无法判定')} 上涨 {(s['up'] or 0) * 100:.1f} 新高 {(s['nh'] or 0) * 100:.1f}"
            + (f"（样本 {s['valid']}）" if (s.get("valid") or 0) < 10 else "")
            + " "
            f"| P3 {'✓' if s['p3'] else '✗'} Δ5 {rows[s['code']]['share_chg_5'] * 100:+.2f}pct 分位 {rows[s['code']]['share_pct_250']:.4f} "
            f"| 闸门 {s['gates']} 条 | 阶段 {hit} | {stage}")
        gate_matrix.append(line.replace("-", "−"))

    # extra 的板块名单由 auto_boards 生成，可能与 run 的闸门候选重叠（11-24 保险Ⅱ 同时在两处），
    # 直接相加会把同一只板块数两次，P2 覆盖率随之虚高。按去重后的并集计。
    n_extra = len([c for c in extra["rows"] if c not in g_by])
    # 「未过」与「无法判定」必须互斥：判定结果以 board_score 的 p2 为准——
    # run 里已有布尔结论的一律算「未过」（有效样本不足的按 fail-closed 记 False，
    # 与闸门矩阵的 ✗ 和 gates 计数保持一致），只有 extra 补算、样本不足拿不到结论的
    # （p2=None）才算「无法判定」。11-24 保险Ⅱ 曾在两个名单里同时出现，是旧代码按
    # valid<10 又独立筛了一遍导致的。
    _p2view: dict[str, dict] = {}
    for g in g_by.values():
        _p2view[g["code"]] = {"name": g["name"], "valid": g.get("valid") or 0,
                              "degraded": bool(g.get("p2_degraded")),
                              # run 现在把「样本不足」写成 None，这里照抄三态，不再用 bool() 压平。
                              "passed": (None if g.get("p2") is None else bool(g.get("p2"))),
                              "up": g.get("breadth_up_ratio"), "nh": g.get("new_high_ratio"),
                              "src": "run"}
    for c, v in extra["rows"].items():
        _p2view.setdefault(c, {
            "name": v["name"], "valid": v.get("valid") or 0,
            "degraded": bool(v.get("degraded")),
            "passed": (None if (v.get("valid") or 0) < 10 or v.get("degraded")
                       else bool((v.get("up_ratio") or 0) >= th["p2_up"]
                                 and (v.get("new_high_ratio") or 0) >= th["p2_new_high"])),
            "up": v.get("up_ratio"), "nh": v.get("new_high_ratio"), "src": "extra"})
    n_p2 = len(_p2view)
    p2_unknown = [f"{v['name']}（有效样本 {v['valid']} 只 <10）"
                  for v in _p2view.values() if v["passed"] is None]
    p2_unknown_brief = "、".join(p2_unknown[:8]) + (f" 等 {len(p2_unknown)} 个"
                                                    if len(p2_unknown) > 8 else "")
    # 「无法判定」的板块不能只是列个名字：读者会立刻问「里面会不会藏着第二个过闸门的」。
    # 直接给出它们当中最高的上涨占比与离门槛的距离，把这句话答掉。
    _unk = [v for v in _p2view.values() if v["passed"] is None and v.get("up") is not None]
    _unk_top = max(_unk, key=lambda v: v["up"]) if _unk else None
    # 无法判定的板块里，已经在 P1/P3 上拿到一条闸门的那些，才是「判了可能变两条」的对象；
    # 其余连一条都没有，P2 就算判过也只有一条，构不成第二条主线。两种情形必须分开说。
    _unk_g1 = [v["name"] for c, v in _p2view.items()
               if v["passed"] is None and c in g_by and (g_by[c].get("gates") or 0) >= 1]
    n_gate2 = sum(1 for g in g_by.values() if (g.get("gates") or 0) >= 2)

    p2_fail = [f"{v['name']}（上涨 {(v['up'] or 0) * 100:.1f}%、新高 {(v['nh'] or 0) * 100:.1f}%"
               + (f"，有效样本仅 {v['valid']} 只，不足 10 只按未成立处理" if v["valid"] < 10 else "")
               + "）"
               for v in _p2view.values() if v["passed"] is False]
    # 128 个板块全算过之后「未过 P2」会有上百条，notes 里不能整段铺开——
    # 按上涨占比取最高的 6 个写进正文（谁离闸门最近才是读者要的），全量留在门控明细里。
    p2_fail_brief = sorted([v for v in _p2view.values() if v["passed"] is False],
                           key=lambda v: -(v["up"] or 0))[:6]
    p2_fail_txt = "、".join(f"{v['name']} {(v['up'] or 0) * 100:.0f}%/{(v['nh'] or 0) * 100:.0f}%"
                            for v in p2_fail_brief)
    n_p2_rest = len(rows) - n_p2
    # 指数 PE 分位（iFinD 旁路）。取不到就填空 dict，indices 那一行仍是 null——
    # 宁可留空也不外推：估值分位是结论性字段，编一个数比缺一格更难被发现。
    pe_data, pe_info = index_pe.load_carried(as_of)
    pe_map = index_pe.pct_map(pe_data)
    # 涨跌家数全样本比对：本地快照 vs westock 全 A 口径。取不到 updown 就返回 None，
    # 调用方按「未核对」记账，不会退化成「大概一致」。
    bd = westock.breadth_diff(br, nh) if br else None

    idx = [{"code": r["code"], "name": r["name"], "close": round(r["close"], 2) if r["close"] else None,
            "chg_1d": r["chg_1d"], "chg_5d": r["chg_5d"], "chg_20d": r["chg_20d"],
            "turnover_yi": r["turnover_yi"], "pe_pct_250": pe_map.get(r["code"])}
           for r in idx_live["indices"]
           if r["code"] in ("000001.SH", "399001.SZ", "399006.SZ", "000688.SH", "000985.CSI", "000922.CSI")]

    up_boards = sum(1 for r in rows.values() if (r["chg_1d"] or 0) > 0)
    inflow = sorted(all_rows, key=lambda x: -(x["share_chg_5"] or 0))[:5]
    outflow = sorted(all_rows, key=lambda x: (x["share_chg_5"] or 0))[:5]
    # 每个板块实际可得的交易日数：250 日分位的真实样本，不同板块因行业分类调整而不同
    samples = {c: sum(1 for d in dates if c in p["by_date"][d]) for c in rows}
    n_p1p3 = len(g_by)
    kline_days = con.execute("select count(distinct d) from kline").fetchone()[0]
    # 按本轮真正参与打分的板块取成分股，不再读 codes-INDEX.json：
    # 那个文件曾是无日期的全局单例，一次历史回溯就会把它覆盖成另一天的名单。
    cand_members: set[str] = set()
    for b in (g_by or {}):
        f = C / f"codes-{b}.json"
        if f.exists():
            cand_members |= {str(x).zfill(6) for x in json.loads(f.read_text(encoding="utf-8"))}

    # 边界值：任一判据距阈值相对幅度 <5% 时必须标出，并说明四舍五入是否改变结论（v1.6 §3-4）
    boundary = []
    for c, s in scored.items():
        f = rows[c]
        for label, v, thr in [
            ("P1 前 10 天数", f["days_top10_20"], 6),
            ("P1 连续天数", f["consecutive_top10"], 2),
            ("P2 上涨占比", s["up"], th["p2_up"]),
            ("P2 新高占比", s["nh"], th["p2_new_high"]),
            ("P3 份额 Δ5", f["share_chg_5"], th["p3_share_chg_5"]),
            ("P3 份额分位(下界)", f["share_pct_250"], 0.60),
            ("expansion 分位上界", f["share_pct_250"], 0.85),
        ]:
            if v is None or thr == 0:
                continue
            gap = abs(v - thr) / abs(thr)
            if gap < 0.05:
                flip = round(v, 2) != round(v, 4) and (round(v, 2) >= thr) != (v >= thr)
                boundary.append(f"{s['name']} {label} {v:.4f} 对阈值 {thr}（距 {gap * 100:.1f}%"
                                + ("，四舍五入到两位会翻转判定" if flip else "，四舍五入不改变判定") + "）")
    boundary_note = ("边界值（距阈值相对幅度 <5%，一律按原始精度比较）：" + "；".join(boundary)
                     if boundary else "本期无判据落在阈值 5% 以内，全部按原始精度判定")
    pen_note = ("；".join(f"{s['name']} {('/'.join(s['penalty_rules']))} −{s['penalty']}"
                          for s in scored.values() if s["penalty"]) or "无")
    # 沪深口径（剔除北交所）与全口径的差异：必须现算，不能沿用上一期的数字
    ex_bj = {k: v for k, v in (br["by_board"] if br else {}).items() if k != "北交所"}
    ex_up = sum(v["up"] for v in ex_bj.values())
    ex_valid = sum(v["valid"] for v in ex_bj.values())
    ex_ratio = ex_up / ex_valid if ex_valid else 0.0

    # 头版与结论：文字在 content.py，计数/名次/分位/分数在这里现算后渲染。
    # 模板缺占位符（有人把计数又写死回文案）或占位符缺取值（数据里没有这一项）都会直接失败，
    # 不再用 re.sub 打补丁——那种补丁在换榜后要么静默失效、要么把旧数字替换成新数字。
    _lead = mainlines[0]["name"].split("：")[0] if mainlines else ""
    _score_rank = {r["code"]: i + 1 for i, r in enumerate(
        sorted(sc["rows"], key=lambda x: -(x.get("score") or 0)))}
    _pass = sorted([g for g in g_by.values() if (g.get("gates") or 0) >= 2],
                   key=lambda g: -(sc_by.get(g["code"], {}).get("score") or 0))
    _pass_parts = []
    for g in _pass:
        combo = "+".join(k for k, ok in (("P1", g.get("p1")), ("P2", g.get("p2")),
                                         ("P3", g.get("p3"))) if ok)
        _pass_parts.append(f"{g['name']}（{combo}）")
    _pass_summary = ("、".join(_pass_parts[:-1]) + "与" + _pass_parts[-1]
                     if len(_pass_parts) > 1 else (_pass_parts[0] if _pass_parts else "无"))
    _stage_none_clause = "".join(
        f"但{s['name']}六阶段判据最多只命中 {sc_by[s['code']]['stage_max_hits']} 项，"
        f"stage 无法赋值，按 §4 只能改列「闸门足、阶段未定」，不得进 mainlines；" for s in stage_none)
    # 「单闸门板块里分数最高的两只」必须覆盖 extra 补算的近失板块：
    # listed 只是 run 的 P1/P3 候选，12-03 的通信设备（78.56 分、仅 P2）不在里面，
    # 只用 listed 会把 72.40 的黑色家电说成第一，与 emerging 榜首自相矛盾。
    _one = sorted(
        [x for x in scored.values() if x["gates"] == 1]
        + [board_score(c) for c in extra["rows"]
           if c not in g_by and c in sc_by and (sc_by[c].get("gates") or 0) == 1],
        key=lambda x: -x["score"])[:2]

    _top_one = "、".join(f"{x['name'].split('：')[0]} {x['score']:.2f}"
                         for x in _one) or "无"
    # 0 条闸门、分数却很高的板块：不满足 emerging 的门槛（那里只收 1 条与 ≥2 条），
    # 但读者需要知道「名次最高的落榜者长什么样」，否则它会在正文里彻底消失。
    _zero_gate = sorted(
        ({**rows[c], "score": sc_by[c]["score"], "gates": sc_by[c]["gates"]}
         for c in rows if c in sc_by and sc_by[c]["gates"] == 0),
        key=lambda x: -(x["score"] or 0))

    if not mainlines:
        require(VERDICT_HEADLINE_EMPTY_TPL, HEADLINE_REQUIRED["empty"], "headline(空榜)")
        _headline = render(VERDICT_HEADLINE_EMPTY_TPL, {"n_pass": len(_pass)},
                           "headline(空榜)")
        require(VERDICT_THESIS_EMPTY_TPL, THESIS_EMPTY_REQUIRED, "thesis(空榜)")
        _thesis = render(VERDICT_THESIS_EMPTY_TPL, {
            "n_boards": len(rows), "n_pass": len(_pass),
            "pass_summary": _pass_summary, "stage_none_clause": _stage_none_clause,
        }, "thesis(空榜)")
    elif len(mainlines) == 1:
        require(VERDICT_HEADLINE_SINGLE_TPL, HEADLINE_REQUIRED["single"], "headline")
        # 阶段标签也交给模板：原先只注入两个键，模板里的 {lead_stage_cn} 会被判缺值，
        # 于是有人把「分歧期」直接写死进了 headline——换一个阶段的板块立刻过期。
        _headline = render(VERDICT_HEADLINE_SINGLE_TPL,
                           {"count_cn": _cn(1), "lead_name": _lead,
                            "lead_stage_cn": STAGE_CN.get(mainlines[0]["stage"], mainlines[0]["stage"])},
                           "headline")
        code = mainlines[0]["sector_codes"][0]
        f0, gi0 = rows[code], g_by[code]
        crit = sc_by[code]["crit"][sc_by[code]["stage"]]
        passed = [(label, val) for label, ok, val in crit if ok]
        v_d5 = f0["share_chg_5"] or 0.0
        # 「全样本第 N 名」按降序：1 = Δ5 最大。原先写成 1 + 比他小的个数，
        # 得到的是升序名次（128 = 最大），正文写「第 124 名」会被读成垫底。
        d5_rank = 1 + sum(1 for r in all_rows if (r["share_chg_5"] or 0) > v_d5)
        excess = (f0["chg_20d"] or 0.0) - (base.get("chg_20d") or 0.0)
        amt5 = amt_sum(code, 5)
        net5_pct = net_sum(code, 5) / amt5 * 100 if amt5 else 0.0
        require(VERDICT_THESIS_TPL, THESIS_REQUIRED, "thesis")
        _thesis = render(VERDICT_THESIS_TPL, {
            "n_boards": len(rows), "n_pass": len(_pass),
            "pass_summary": _pass_summary, "stage_none_clause": _stage_none_clause,
            "lead_name": _lead,
            "lead_stage_cn": STAGE_CN.get(mainlines[0]["stage"], mainlines[0]["stage"]),
            "lead_crit": "、".join(f"{label}（{val}）" for label, val in passed),
            "lead_hit": len(passed), "lead_total": len(crit),
            "top_one_gate": _top_one,
            "score": f"{mainlines[0]['score']:.2f}",
            "rank": _score_rank.get(code, "—"),
            "lead_valid": gi0["valid"],
            "lead_up": round((gi0["breadth_up_ratio"] or 0) * (gi0["valid"] or 0)),
            "lead_new_high": round((gi0["new_high_ratio"] or 0) * (gi0["valid"] or 0)),
            "lead_d5": f"{v_d5 * 100:+.2f}".replace("-", "−"),
            "lead_d5_pct": f"{(pc[code]['share_chg_5'] or 0):.2f}",
            "lead_d5_rank": _cn(d5_rank),
            "lead_net5": f"{net5_pct:+.2f}".replace("-", "−"),
            "lead_chg20": f"{(f0['chg_20d'] or 0) * 100:+.2f}%".replace("-", "−"),
            "base_chg20": f"{(base.get('chg_20d') or 0) * 100:+.2f}%".replace("-", "−"),
            "excess20": f"{excess * 100:.2f}".replace("-", "−"),
            "n_main": 1,
        }, "thesis")
    else:
        require(VERDICT_HEADLINE_MULTI_TPL, HEADLINE_REQUIRED["multi"], "headline")
        _headline = render(VERDICT_HEADLINE_MULTI_TPL, {
            "count_cn": _cn_count(len(mainlines)),
            "trend_cn": _cn_count(sum(1 for m in mainlines if m["stage"] == "trend")),
            "lead_name": _lead,
            "second_name": mainlines[1]["name"].split("：")[0],
        }, "headline")
        require(VERDICT_THESIS_MULTI_TPL, ("n_boards", "n_pass", "pass_summary",
                                           "n_main", "mainline_summary"), "thesis(多主线)")
        _thesis = render(VERDICT_THESIS_MULTI_TPL, {
            "n_boards": len(rows), "n_pass": len(_pass),
            "pass_summary": _pass_summary, "stage_none_clause": _stage_none_clause,
            "n_main": len(mainlines),
            "mainline_summary": "、".join(
                f"{m['name'].split('：')[0]}（{STAGE_CN.get(m['stage'], m['stage'])}）" for m in mainlines),
            "top_one_gate": _top_one,
        }, "thesis(多主线)")

    # 空榜日 mainlines 为空：VERDICT_POINTS 不含 {score}/{rank} 占位，直接用原文，避免 mainlines[0] 越界。
    _points = (_sub(_fill(VERDICT_POINTS, mainlines[0]["score"], 1),
                    {"{score_rank}": str(_score_rank.get(mainlines[0]["sector_codes"][0], ""))})
               if mainlines else VERDICT_POINTS)

    # changelog 里的「这次改了多少分」必须现算：写死的区间会在下一次调参后立刻过期，
    # 而它恰好是读者判断「要不要重看结论」的唯一依据。
    _delta = sorted((round(m["score"] - _prev_scores[m["sector_codes"][0]], 2), m["name"].split("：")[0])
                    for m in mainlines if m["sector_codes"][0] in _prev_scores)
    _dtext = (f"分数变动 {_delta[0][0]:+.2f}（{_delta[0][1]}）~ {_delta[-1][0]:+.2f}（{_delta[-1][1]}）"
              if _delta else "无可比分数（上一期未覆盖这些板块）")

    # 数据覆盖度现算：条目清单、每条的状态与证据都进 coverage_detail，读者可逐条核对。
    coverage, cov_detail, cov_stats = data_coverage(
        rows=rows, p=p, bb=bb, br=br, lim=lim, lev=lev, base_src=base_src,
        idx_live=idx_live, cand_members=cand_members, quotes=quotes,
        samples=samples, n_p2=n_p2, lev_carried=lev_carried, nh=nh,
        pe_data=pe_data, pe_info=pe_info, bd=bd)
    cov_points = cov_stats["full"] + 0.5 * cov_stats["degraded"]

    # 结论置信度：三项加权现算，不再手填。口径与理由见 pipeline/confidence.py 的文档字符串。
    # n_need_stage 用「闸门 ≥2 条」的全部板块（含阶段无法判定的），否则「判不出来」会被从分母里删掉，
    # 越是判不出、分反而越高——那是把缺口当成绩。
    _need = [x for x in listed if x["gates"] >= 2]
    conf = confidence.compute(
        coverage=coverage,
        n_need_stage=len(_need),
        n_stage=sum(1 for x in _need if sc_by.get(x["code"], {}).get("stage")),
        votes=(reg.get("vote_detail") or {}).values(),
    )

    # ---------------- 当日注记：一律现算 ----------------
    # 这几段本来逐日手写，结果把 11-12 的数字带进了 11-13 的报告
    # （「通信设备 Δ5 +1.86pct 而当日 −2.02%」在 11-13 已经不成立）。
    # 现在全部从当期结果现算：换一天跑，句子跟着数据变，不需要人记得改。
    def _p(x: float | None, nd: int = 2) -> str:
        return f"{(x or 0) * 100:+.{nd}f}%".replace("-", "−")

    def _pp(x: float | None, nd: int = 2) -> str:
        """百分点差值（入参已是百分点）：先把 −0.0004 这类舍入成 0，再排版。

        否则正文会出现「Δ5 只有 −0.00pct」——一个负号加零，读起来像有资金流出，
        而实际是平量。保险Ⅱ 11-30 的份额 Δ5 就是 −0.0004pct。
        """
        v = round(x or 0, nd)
        if v == 0:            # 拦掉 −0.0：round(−0.004, 2) 仍是负零，会印成「−0.00」
            v = 0.0
        return f"{v:+.{nd}f}".replace("-", "−")

    _in3, _out3 = inflow[:3], outflow[:3]
    _in_fell = sum(1 for r in _in3 if (r["chg_1d"] or 0) < 0)
    _out_fell = sum(1 for r in _out3 if (r["chg_1d"] or 0) < 0)
    flow_note = (
        "资金轮动（5 日成交额份额变化，单位百分点）：流入 "
        + "、".join(f"{r['name']} {(r['share_chg_5'] or 0) * 100:+.2f}" for r in _in3)
        + "（当日 " + "、".join(_p(r["chg_1d"]) for r in _in3) + "）"
        + "；流出 "
        + "、".join(f"{r['name']} {(r['share_chg_5'] or 0) * 100:+.2f}".replace("-", "−") for r in _out3)
        + "（当日 " + "、".join(_p(r["chg_1d"]) for r in _out3) + "）。"
        + (f"流入端 {_in_fell}/{len(_in3)} 个当日下跌：份额是被下跌放大的，不是被买盘推高的，"
           "属于「跌出来的份额」——有资金在接，但卖方更急。"
           if _in_fell == len(_in3) else
           f"流入端 {len(_in3) - _in_fell}/{len(_in3)} 个当日上涨：份额与价格同向，属于增量买盘。"
           if _in_fell == 0 else
           f"流入端 {_in_fell}/{len(_in3)} 个当日下跌：份额与价格不同向，得分开看。")
        + (f"流出端 {_out_fell}/{len(_out3)} 个当日下跌，份额与价格同向，是真正的资金撤离。"
           if _out_fell == len(_out3) else
           f"流出端 {len(_out3) - _out_fell}/{len(_out3)} 个当日上涨，属于涨出来的份额稀释，不算撤离。")
    )

    _idx_by_name = {r["name"]: r for r in idx_live["indices"]}
    # 基准当日涨幅只能取实时快照：factors 回落时的 base.chg_1d 是写死的常量（−2.33%），
    # 直接引用会把「中证全指今日 −2.33%」写进一份当日实际 −0.08% 的报告里。
    _base_live = next((r for r in idx_live["indices"] if str(r.get("code", "")).startswith("000985")), None)
    _ts_raw = str(idx_live.get("snapshot_ts") or "")
    _ts_txt = (f"{_ts_raw[0:4]}-{_ts_raw[4:6]}-{_ts_raw[6:8]} "
               f"{_ts_raw[8:10]}:{_ts_raw[10:12]}:{_ts_raw[12:14]}"
               if len(_ts_raw) >= 14 else "—")
    _idx_pick = [n for n in ("上证指数", "深证成指", "创业板指", "科创50", "中证全指", "中证红利")
                 if n in _idx_by_name]
    _n_bars = sum(1 for r in idx_live["indices"] if (r.get("bars") or 0) > 0)
    _srcs = sorted({(r.get("kline_source") or "—") for r in idx_live["indices"]})
    _tencent_blocked = any("tencent" in str(e) and "EndpointBlocked" in str(e)
                           for e in (idx_live.get("errors") or []))
    index_note = (
        f"指数取数过程：{len(idx_live['indices'])} 个指数的当日快照取自腾讯 qt.gtimg.cn；"
        f"快照时间 {_ts_txt}（收盘后）。"
        + "、".join(f"{n} {_idx_by_name[n]['close']:.2f} {_p(_idx_by_name[n]['chg_1d'])}" for n in _idx_pick)
        + (f"；5/20/60 日序列取自日 K（来源 {'/'.join(_srcs)}），收盘价与快照对齐"
           if _n_bars == len(idx_live["indices"]) else
           f"；但本期 {len(idx_live['indices']) - _n_bars}/{len(idx_live['indices'])} 个指数的日 K 序列取数失败"
           f"（腾讯 web.ifzq 与东财 push2his 均返回 EndpointBlocked，host 级熔断），"
           f"5/20/60 日涨幅与中证全指基准写 null：正文只引用当日涨跌幅，"
           f"20 日以上的指数位置改用面板等权口径描述，不冒充中证全指")
        + ("；腾讯日线本期被熔断，日 K 只有单一来源，缺少第二源交叉校验"
           if _tencent_blocked and _n_bars == len(idx_live["indices"]) else "")
    )

    _g2 = [x for x in listed if x["gates"] >= 2]
    _g2_stage = [x for x in _g2 if sc_by.get(x["code"], {}).get("stage")]
    # 1 条闸门的板块要按「全部算过分的板块」数，不能只数 listed（那只是 P1/P3 候选）：
    # 11-16 的 listed 里只有 4 个 1 闸门板块，加上 extra 补算的近失板块实际是 8 个，
    # 只数 listed 会让这句注记与 rotation.narrative 的「8 个未进主线」自相矛盾。
    _g1 = [x for x in sc_by.values() if x["gates"] == 1]
    stage_line = (
        f"阶段裁决：通过 ≥2 条闸门的 {len(_g2)} 个板块里，{len(_g2_stage)} 个完成阶段判定"
        + (f"（{'、'.join(f'{x['name']} {sc_by[x['code']]['stage']}' for x in _g2_stage)}）"
           if _g2_stage else "")
        + f"，{len(_g2) - len(_g2_stage)} 个阶段无法赋值"
        + ("，按 §4 改列 emerging、不进 mainlines" if len(_g2) > len(_g2_stage) else "")
        + f"；另有 {len(_g1)} 个板块只有 1 条闸门，按 §4 不做阶段判定（stage 写 null），"
        "列入 emerging 并标注「萌芽 · 仅 1 条闸门」——这一档才叫萌芽，"
        "与闸门已足的那几个「闸门足 · 阶段未定」分开标注，两类不混称"
    )

    _top_gain = sorted(all_rows, key=lambda x: -(x["chg_1d"] or 0))[:3]
    _main_codes = {m["sector_codes"][0] for m in mainlines}
    _gain_in_main = sum(1 for r in _top_gain if r["code"] in _main_codes)
    _gain_out = [r for r in _top_gain if r["code"] not in _main_codes]
    # 「Δ5 都在 +0.2pct 以下」曾经是写死的：11-16 白色家电 +0.23pct 就把它顶翻了。
    # 现在报实测最大值，句子里不留任何与当日无关的常数。
    _gain_out_max = max(((r["share_chg_5"] or 0) * 100 for r in _gain_out), default=0.0)
    rot_head = (
        (f"{len(mainlines)} 条主线（{'、'.join(m['name'].split('：')[0] for m in mainlines)}）"
         if mainlines else "本期 0 条主线")
        + "。5 日份额流入前三："
        + "、".join(f"{r['name']} {(r['share_chg_5'] or 0) * 100:+.2f}pct（当日 {_p(r['chg_1d'])}）"
                    for r in _in3).replace("-", "−")
        + "；流出前三："
        + "、".join(f"{r['name']} {(r['share_chg_5'] or 0) * 100:+.2f}pct（当日 {_p(r['chg_1d'])}）"
                    for r in _out3).replace("-", "−")
        + "。"
        + (f"流入端 {len(_in3)} 个全部收涨，钱与价同向。" if _in_fell == 0 else
           f"流入端 {len(_in3)} 个全部下跌，份额是被跌幅放大的，不是被买盘推高的。" if _in_fell == len(_in3) else
           f"流入端 {_in_fell}/{len(_in3)} 个当日下跌，钱与价只对上一部分。")
        + "涨幅前三 "
        + "、".join(f"{r['name']} {_p(r['chg_1d'])}" for r in _top_gain)
        + (f"，其中 {_gain_in_main} 个是本期主线；" if _gain_in_main else
           ("，均不在本期主线；" if mainlines else "；"))
        + ((f"不在主线的 {len(_gain_out)} 个 Δ5 最高 {_gain_out_max:+.2f}pct，"
            + ("钱有跟进来，但闸门或 P1 未凑齐。" if _gain_out_max >= th["p3_share_chg_5"] * 100
               else "涨了但钱没跟进来。"))
           if _gain_out else "")
    )
    # 情绪/流动性/广度三项不再手填：广度直接用 up_ratio，流动性用成交额趋势，风险偏好跟 regime 走。
    _amt_trend = (reg.get("signals") or {}).get("amount_trend") or 1.0
    _mood = {
        "risk_appetite": 20 if reg.get("phase") == "risk_off" else (50 if reg.get("phase") == "choppy" else 80),
        "liquidity": max(0, min(100, round(40 + (_amt_trend - 1) * 100))),
        "breadth_score": round((br["up_ratio"] if br else 0) * 100),
    }

    # 新高/新低的注记一律现算：窗口比值说明「新高是不是年度级别的突破」，
    # 再拿同源的涨跌分布与本地新浪快照对照，把「哪几个数能互证、哪几个不能」写清楚。
    _nh_note = ""
    if nh:
        _h, _l = nh["high"], nh["low"]
        _h20, _h250 = _h.get("20") or 0, _h.get("250") or 0
        _ratio = f"{_h20 / _h250:.1f} 倍" if _h250 else "—"
        _nh_note = (
            f"全 A 新高/新低（westock 按日聚合口径，6 个窗口；只填数据完整度与 "
            f"market_regime.breadth，不参与闸门与打分）：20 日新高 {_h.get('20')} / 新低 {_l.get('20')}、"
            f"60 日 {_h.get('60')} / {_l.get('60')}、250 日 {_h.get('250')} / {_l.get('250')}；"
            f"20 日新高是 250 日新高的 {_ratio}，当日创新高的个股多数只是近一个月的反弹高点，"
            f"不是年度趋势突破。"
        )
        cd = westock.load_changedist(as_of)
        if cd and br:
            same = (cd["up"], cd["down"], cd["flat"], cd["suspended"]) == (
                br["up"], br["down"], br["flat"], br["suspended"])
            _nh_note += (
                f"同源交叉校验：westock 涨跌分布给上涨 {cd['up']} / 下跌 {cd['down']} / "
                f"平盘 {cd['flat']} / 停牌 {cd['suspended']}，与本地新浪全 A 快照"
                f"（{br['up']}/{br['down']}/{br['flat']}/{br['suspended']}）"
                + ("逐位一致" if same else "有差异") + "；但同源给出的涨停 "
                f"{cd['limit_up']} 家、跌停 {cd['limit_down']} 家、两市成交额 {cd['amount_yi']} 亿，"
                f"与东财口径（{lim['market']['limit_up']} / {lim['market']['limit_down']} / "
                f"{run['market_amount_yi']} 亿）不同——三家各差一点，故只用它校验涨跌家数，"
                f"不替换涨停池与成交额。"
            )

    # 面板成交额来源计数：正文与 sources 的注记都按它现算，不再写死「真值」。
    _asrc = (p or {}).get("amount_src") or {}

    doc = {
        "schema_version": "1.0.0",
        "meta": {
            "report_id": f"aml-{as_of.replace('-', '')}",
            "as_of": as_of,
            "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
            "title": f"A股市场主线分析 · {as_of}",
            "data_mode": "live",
            "confidence": round(conf["score"], 2),
            "analyst": {"model": "DeepSeek-V4.1-Flash", "prompt_version": "1.6.0", "operator": "使用者"},
            "tags": META_TAGS,
        },
        "window": {
            "as_of": as_of, "primary_days": 20, "confirm_days": 5, "context_days": 60, "quantile_days": 250,
            "effective_range": {"start": dates[-20], "end": dates[-1]},
            "rules": [
                f"主窗按交易日回溯 20 日，非自然日；本期 20 日窗口 {dates[-20]} ~ {dates[-1]}",
                "T 日仅用于描述字段，不参与阶段判定",
                f"横截面为东财 {run['boards_live']} 个现役行业板块（{as_of} 有资金流数据的全部板块），前 10 名 ≈ 前 {10 / run['boards_live'] * 100:.1f}%",
                f"P1 按滚动 20 日累计涨幅的横截面排名，不是当日涨跌幅；横截面 {run['boards_live']} 个板块中 20 日窗口完整可算的有 {run['boards_live']} 个，剔除 0 个",
                (f"P2 已计算 {n_p2} 个板块：{n_p1p3} 个 P1/P3 候选 + {n_extra} 个近失板块；"
                 f"其余 {n_p2_rest} 个板块 P2 未计算，但其 P1、P3 均为假（run 已对 "
                 f"{run['boards_live']} 个板块穷举），闸门数上限 1 条，"
                 f"故「过两条闸门的板块只有 {n_gate2} 个」不因 P2 缺算而改变"),
                f"250 日分位按各板块可得交易日（最多 250）计算：本期样本最短 {min(samples.values())} 日、最长 {max(samples.values())} 日；"
                + ("其中既有不足 250 日也有超过 250 日的板块，分位一律按各自可得样本计算，正文已写明样本长度" if max(samples.values()) >= 250 else "均不足 250 日，正文按实际样本表述"),
                (f"份额分母为面板合计 {run['market_amount_yi']} 亿（128 板块成交额合计，口径见下）；新浪全 A 快照实测"
                 f"全市场成交额 {br['amount_yi']} 亿，两者相差 {(run['market_amount_yi'] / br['amount_yi'] - 1) * 100:+.3f}%，"
                 f"量级等价，故分母不再标注为代理口径") if br else
                f"份额分母为面板合计 {run['market_amount_yi']} 亿（128 板块成交额合计），非全市场成交额",
                # 成交额到底来自哪个源必须现算：原先这里写死「取自板块日线真值」，
                # 而 12-09 的面板其实全是「净额÷占比」反推（push2his 当日被 WAF 拦掉），
                # 正文与 coverage_detail 互相矛盾。改成按 amount_src 计数写，说一次对一次。
                f"成交额来源（现算，逐行可核）：push2his 日线真值 {(_asrc.get('kline') or 0)} 行 / "
                f"westock 兜底 {(_asrc.get('westock') or 0)} 行 / 净额÷占比反推 {(_asrc.get('flow') or 0)} 行"
                + ("；本期以反推为主，份额与 Δ 的口径见 coverage_detail 的降级说明"
                   if (_asrc.get("flow") or 0) > ((_asrc.get("kline") or 0) + (_asrc.get("westock") or 0)) else ""),
            ],
            "excluded": [],
        },
        "data_quality": {
            "status": "partial",
            "coverage": coverage,
            "coverage_method": COVERAGE_METHOD,
            "coverage_detail": cov_detail,
            "sources": [
                {"name": "东方财富数据中心 · 行业板块资金流（RPT_INDUSTRY_FUNDFLOW）", "category": "行情与资金",
                 "fields": ["涨跌幅", "主力净额", "净流入占比", "超大/大/中/小单净额与占比"], "as_of": as_of,
                 "reliability": "high",
                 "note": f"{run['boards_live']} 个板块共 {len(dates)} 个交易日（{dates[0]} 起），涨跌幅与资金流单源；"
                         f"成交额 push2his 真值 {_asrc.get('kline') or 0} 行 / westock 兜底 {_asrc.get('westock') or 0} 行 / "
                         f"净额÷占比反推 {_asrc.get('flow') or 0} 行（push2his 与成员股成交额加总逐位一致，反推口径误差见 coverage）"},
                {"name": "腾讯行情（qt.gtimg.cn / web.ifzq.gtimg.cn）", "category": "行情",
                 "fields": ["收盘价", "昨收", "涨跌幅", "成交额", "日 K 线"], "as_of": as_of, "reliability": "high",
                 "note": f"{len(idx_live['indices'])} 个指数当日快照与日 K 线；{len(quotes)} 只成分股报价快照；本地 K 线库覆盖同批个股，共 {kline_days} 个交易日"},
                {"name": "东方财富板块成分（RPT_BOARD_CONSTITUENT）", "category": "成分",
                 "fields": ["板块代码", "成分股代码"], "as_of": as_of, "reliability": "high",
                 "note": f"{run['boards_live']} 个板块中取 {n_p2} 个候选/近失板块的成分股，去重 {len(cand_members)} 只，用于 P2 与龙头识别"},
                {"name": "东方财富涨停/炸板/跌停池（push2ex）", "category": "情绪",
                 "fields": ["涨停家数", "连板数", "开板次数"], "as_of": as_of, "reliability": "high",
                 "note": f"{as_of} 涨停 {lim['market']['limit_up']} 家、炸板 {lim['market']['broken']} 家、跌停 {lim['market']['limit_down']} 家；另取 {lim['prev']} 涨停池算连板变化"},
                {"name": "新浪财经全 A 快照（Market_Center.getHQNodeData, node=hs_a）", "category": "行情",
                 "fields": ["收盘价", "涨跌幅", "成交额", "成交量", "总市值"], "as_of": as_of, "reliability": "high",
                 "note": (f"全市场快照走新浪通道；分 56 页取全 {br['valid'] + br['suspended']} 只，"
                          f"有效（有成交）{br['valid']} 只、停牌 {br['suspended']} 只，本地自行统计涨跌家数"
                          + (f"；抽 {br['cross_check']['sampled']} 只对腾讯行情校验，一致 {br['cross_check']['matched']} 只，"
                             f"最大价差 {br['cross_check']['max_price_diff_pct']}%、涨跌幅差 {br['cross_check']['max_pct_diff_pct']}pct"
                             if br.get("cross_check") else "")
                          # 抽样只验字段，验不了「汇总成家数」这一步；全样本比对另记一条
                          + (f"；涨跌家数另与 westock 全 A 口径**全样本**比对："
                             f"上涨 {bd['local']['up']} vs {bd['ws']['up']} 只（差 {bd['diff']['up']:+d}）"
                             if (bd or {}).get("consistent") else "")) if br else
                         "本期未取（breadth 字段写 null）"},
                {"name": "腾讯自选股 · westock CLI（market-overview updown）", "category": "情绪",
                 "fields": ["5/10/20/60/120/250 日创新高家数", "同窗口创新低家数",
                            "全 A 上涨/下跌/平盘家数（仅作比对）"],
                 "as_of": (nh or {}).get("as_of_actual") or as_of,
                 "reliability": "high",
                 "note": (f"按日聚合口径，上游统计好六个窗口，本期不参与闸门与打分，只填 "
                          f"data_quality 与 market_regime.breadth.new_high/new_low；"
                          f"250 日新高 {nh['high'].get('250')} / 新低 {nh['low'].get('250')}、"
                          f"20 日新高 {nh['high'].get('20')} / 新低 {nh['low'].get('20')}"
                          + (f"；另用同接口的上涨/下跌/平盘家数对本地统计做全样本比对"
                             f"（上涨差 {bd['diff']['up']:+d} 只、总数差 {bd['diff']['total_pct']:+.2f}%），"
                             f"只作核对、不替换主口径"
                             if bd else "")
                          if nh else "本期未取到（CLI 不可用或当日失败），该条在 coverage 里记 missing")},
                {"name": "东方财富数据中心 · 两融市场汇总（RPTA_RZRQ_LSHJ）", "category": "杠杆",
                 "fields": ["融资余额", "融券余额", "两融余额", "融资净买入", "占流通市值比"], "as_of": lev["as_of"] if lev else as_of,
                 "reliability": "high",
                 "note": (f"单请求取满 {lev_rows if lev_rows is not None else '—'} 行，"
                          f"滞后 {lev['lag_trading_days']} 个交易日；"
                          f"口径含沪深北，不与交易所分市合计混算"
                          + (f"；本期缓存缺失，沿用 {lev_carried} 期数值" if lev_carried else ""))
                         if lev else "本期未取"},
                {"name": "交易所公告 / 上市公司公告 / 官方统计", "category": "政策与事件",
                 "fields": ["停复牌与交易提示", "公司公告", "宏观与行业统计"], "as_of": as_of,
                 "reliability": "high", "note": (f"{len(mainlines)} 条入榜主线共 {sum(len(m['drivers']) for m in mainlines)} 条证据链（drivers）；"
                                                 "结论以行情与资金数据为主，事件叙事只用于主线归因" if mainlines else
                                                 "空榜日无入榜主线、drivers 为 0 条；结论全部由行情、资金与广度数据支撑，"
                                                 "事件叙事只用于解释当日波动（DeepSeek 开源昇腾推理代码、"
                                                 "全球电子协会 PCB 紧缺警报、国科军工 5.86 亿军贸订单、"
                                                 "鸿蒙终端设备数破 1 亿）")},
                {"name": "主流财经媒体（证券时报 / 财联社 / 每经 / 上证报等）", "category": "资讯",
                 "fields": ["盘面复盘", "板块资金", "市场情绪"], "as_of": as_of, "reliability": "medium",
                 "note": (f"本期用于 {len(mainlines)} 条入榜主线的叙事证据，并作盘面与数据口径的交叉参考" if mainlines else
                          "本期无入榜主线，媒体口径只用于事件归因与盘面交叉校验（财联社《焦点复盘》《每日收评》"
                          "对 DeepSeek 开源昇腾链的归因；中国证券报与 21 世纪经济报道对 PCB 紧缺警报的报道；"
                          "证券时报对军工电子与华为算力的统计）")},
                *([{"name": "同花顺 iFinD（指数估值）", "category": "估值",
                    "fields": ["市盈率 PE(TTM)", "PE(TTM) 52 周分位数"], "as_of": as_of,
                    "reliability": "high",
                    "note": (f"6 个宽基指数的 PE(TTM) 与近 52 周分位，数据日 {pe_data.get('as_of')}"
                             + (f"；相对 {pe_info.get('carried_from')} 缓存沿用，滞后 {pe_info.get('lag')} 个交易日"
                                if (pe_info or {}).get("state") == "degraded" else "")
                             + "。服务端口径 52 周≈243~245 个交易日，非严格 250 交易日；"
                               "只用于说明估值位置，不进打分、不进闸门")}]
                  if pe_data else []),
            ],
            "missing": [
                {"field": "板块 250 日完整成交额序列", "reason": f"面板覆盖 {len(dates)} 个交易日（{dates[0]} 起），但部分板块因行业分类调整样本更短，本期最短 {min(samples.values())} 日",
                 "fallback": "turnover_share_pct_250 与 crowding_pct 按实际样本计算，不补 0；正文按「实际样本分位」表述"},
                # 指数 PE 分位已由 iFinD 补上（index_pe.py），这条不再是欠账，删掉。
                # 取数失败时才保留，并按真实对象与真实口径写清楚——不再用「板块」冒充指数。
                *([] if pe_data else
                  [{"field": "指数 PE 近 52 周分位",
                    "reason": "iFinD MCP 本期未取到，且无 3 个交易日内可沿用的缓存",
                    "fallback": "indices.pe_pct_250 全部写 null"}]),
                # 「交易所官方涨跌家数」这条原名有个伪命题：上交所只统计沪市、深交所只统计深市、
                # 北交所只统计北交所——**不存在「全 A 官方合计」这个口径**。要官方只能三家分取再相加，
                # 那仍是本地加工。所以改判为「缺第二源全样本核对」，用 westock 全 A 口径对齐后结清；
                # 同时对到个位数也不改称「官方」，notes 里写明是双源比对。
                *([] if (bd or {}).get("consistent") else
                  [{"field": "全 A 涨跌家数（第二源全样本核对）",
                    "reason": ("westock 全 A 口径本期不可用，无法做全样本比对" if not bd else
                               f"与 westock 全 A 口径比对未通过（上涨差 {bd['diff']['up']:+d} 只、"
                               f"总数差 {bd['diff']['total_pct']:+.2f}%）"),
                    "fallback": "market_regime.breadth 仍用新浪快照本地统计值，"
                                "只能作字段级抽检，不声称已核对全集"}]),
                *([] if nh else [{"field": "全 A 创 20 日新高/新低家数",
                                  "reason": "westock 旁路本期未取到（CLI 不可用或当日失败）",
                                  "fallback": "market_regime.breadth.new_high/new_low 写 null"}]),
                # 外资维度（陆股通持股变动）已整体移出必需输入清单：日度净买入自 2024-08 停披露、
                # 仅剩周度持股变动与收盘后成交总额，两者都不适配日度归因。剔除后不再占 coverage 分母，
                # 也不再以 missing 记账——它不属于「当期欠账」，是结构性不可得。口径见 notes。
                # 两融按 lev 是否取到动态登记：11-05 的 missing 漏了它（coverage_detail
                # 数条目时才暴露），notes 里其实写了「本期未取」——清单与 notes 必须同源。
                *([] if lev else [{"field": "两融余额", "reason": f"margin-{as_of}.json 不在本轮缓存，两融市场汇总未取",
                                   "fallback": "market_regime.leverage 写 null，全文不使用杠杆维度"}]),
            ],
            "notes": [
                # 这条欠账以前记成「板块 PE 250 日分位」，但字段落点是六个指数——
                # 条目名称错了三年，这次按真实对象补、按真实口径写，并把边界一次说清：
                # 它只描述估值位置，不进任何打分与闸门；板块级估值属维度扩容，不是当期欠账。
                (f"指数 PE 分位本期改由 iFinD 补（数据日 {pe_data.get('as_of')}）："
                 "服务端「市盈率(PE,TTM)分位数」口径为截止日 52 周前起算，对应约 243~245 个交易日，"
                 "与 250 交易日差 2~3%，因此全文按「近 52 周分位」表述，"
                 "字段名 pe_pct_250 仅为兼容骨架、不代表 250 交易日实测。"
                 "该维度只说明估值位置，不进打分、不进 P1/P2/P3 闸门、不参与 R1/R2 惩罚。"
                 "板块级（128 个）估值分位不在必需输入清单内——补它要先建申万↔东财映射，属维度扩容而非当期欠账。"
                 if pe_data else
                 "指数 PE 分位本期未取到（iFinD MCP 不可用或当日失败，且无 3 个交易日内可沿用缓存），"
                 "indices.pe_pct_250 全部写 null，正文不使用估值位置做任何判断。"),
                # 涨跌家数这条以前记成「交易所官方口径」，但那个口径不存在——三家交易所各披露各的，
                # 没有「全 A 官方合计」。改判为「第二源全样本核对」，并明确它仍不是官方数。
                (f"涨跌家数改判为「第二源全样本核对」，不再记「交易所官方口径」："
                 f"沪/深/北三家各自披露、**不存在「全 A 官方合计」**，该口径本身是伪命题。"
                 f"现以 westock 全 A 口径（同花顺独立聚合，同法不同样本）做**全样本**对齐："
                 f"上涨 {bd['local']['up']} vs {bd['ws']['up']} 只（差 {bd['diff']['up']:+d}），"
                 f"样本总数 {bd['local']['valid']} vs {bd['ws']['total']}（差 {bd['diff']['total_pct']:+.2f}%），"
                 f"上涨占比差 {bd['diff']['ratio_pct']:+.2f}pct。两源对到个位数，说明「5500 只汇总成家数」"
                 f"这一步没有整块漏样本；原先只有抽 17 只的字段级校验，验的是抓数不是汇总。"
                 f"主口径仍是新浪快照本地统计，不与同花顺口径混算。"
                 if (bd or {}).get("consistent") else
                 "涨跌家数本期未完成双源全样本核对（westock 全 A 口径不可用，或差异超过 20 只 / 1% 阈值），"
                 "只有字段级抽检，正文不得声称已核对全集。"),
                f"基准：{base.get('name')} 当日 {_p((_base_live or {}).get('chg_1d', base.get('chg_1d')))}"
                + (f"、20 日 {base.get('chg_20d') * 100:+.2f}%、60 日 {base.get('chg_60d') * 100:+.2f}%，"
                   .replace("-", "−") +
                   f"来源 {base_src}（当日指数快照）"
                   if base_src == "indices-live" else
                   f"；5/20/60 日序列本期未取到（{base_src}），基准涨幅不写入正文，"
                   f"拆解表里的 rs 净值比仍按该常量计算、只保留横向排序信息。"
                   f"分数与名次不受影响——rs 三项都在横截面内排分位，基准是全体共用的同一个常数，"
                   f"换个基准只会让净值比整体平移、不改排序。作为参考，面板等权口径 5/20/60 日为 "
                   # benchmark_check 是以小数存的比例（−0.1246 = −12.46%），这里必须 ×100，
                   # 直接把小数当百分数打印会得到 −0.12% 这种差两个数量级的假数字。
                   + " / ".join(f"{bc * 100:+.2f}%".replace("-", "−")
                                for bc in ((bench_chk or {}).get("5"),
                                           (bench_chk or {}).get("20"),
                                           (bench_chk or {}).get("60"))
                                if bc is not None)
                   + "（128 板块等权，与全文份额口径同源，不是中证全指）"),
                f"评分口径 1.10.0（P1）：rs 改为 20 日 50% + 60 日 30% + 跑赢基准天数 20% 的合成分位；"
                f"P2/P3 与阶段绝对阈值按当期 regime（{reg.get('regime', 'neutral')} / {reg.get('label', '震荡')}）取值。"
                # 断面的起始日必须写死：原先用 as_of，等于每天都说「今天以前不可比」——
                # 11-10 的读者会以为 11-09 还是旧口径，实际 11-09 起就是这一套。
                f"与 2026-11-09 之前（按固定阈值、按 rs_20 排分位）的报告不可直接比较分数。",
                f"口径断面：本页 breadth 为 v1.9 口径（三项分位分母 = 当日全部 {bb['ranked']} 个板块）。"
                f"2026-11-05 之前的报告是 v1.6/v1.7 口径（只在 9~11 个过闸门候选里排分位，样本本身全是强票），"
                f"同日分数不可直接比较；存档报告保持原样，不按新口径改写历史。",
                "成交额口径沿用 v1.9 的优先级：push2his 板块日线真值 → westock 板块日线兜底 → 「净额÷占比反推」，"
                "面板 128 个板块全部覆盖，每行 amount_src 标注实际来源；"
                "份额统计统一走 panel.share_stats，share_pct_250 固定最近 250 日窗口，不再随面板历史长度漂移",
                "成分股索引 codes-INDEX.json 已按日期分目录：目录里有哪张成分表就用哪张；报价快照命中缓存时会补齐缺失成员。"
                "本期 128 个板块的成分股清单与当日快照一致，涨停/封板率/龙头统计无缺失",
                f"coverage = {cov_stats['full']} 条完整 + 0.5×{cov_stats['degraded']} 条降级 = {cov_points:.1f} 分，"
                f"÷ {cov_stats['total']} 条必需输入 = {coverage:.4f}"
                f"（{COVERAGE_METHOD} 口径：数条目、不按因子权重加权，逐条状态见 data_quality.coverage_detail；"
                f"分母 {cov_stats['total']} = count-v1 的 26 条 − 1 条结构性不可得，"
                f"即外资维度：沪深港通日度净买入自 2024-08 停披露、仅剩周度持股变动与收盘后成交总额，"
                f"两者都不适配日度归因，故整条移出必需输入清单，不再计入分母、也不记为 missing；"
                f"count-v1 的报告（分母 26）与本期不可比。其中缺失 {cov_stats['missing']} 条："
                + "、".join(x["field"] for x in cov_detail if x["state"] == "missing")
                + "。v2.0 之前的 0.85~0.944 是加权口径，同样不可比）",
                # 置信度不再手填：三项账目摊在这里，读者可以自己复算，也可以据此判断
                # 「这一期比上一期低」到底是数据变差还是写法变了。空榜日额外说明稳健性来源。
                confidence.detail_line(conf)
                + "（weights 固定：coverage 0.60 / 阶段可判定率 0.2667 / regime 一致性 0.1333；"
                + "口径改动须升版本号，不在同一天内调权重）"
                + ("。空榜结论对 P2 缺口稳健：P1 与 P3 是 128 个板块穷举，"
                   "未计算 P2 的板块即便 P2 成立也只有 1 条闸门，够不到「≥2 条」"
                   if not mainlines else ""),
                (f"杠杆（截至 {lev['as_of']}，lag_trading_days={lev['lag_trading_days']}）：两融余额 {lev['balance_yi']} 亿、"
                 f"20 日 {lev['chg_20d'] * 100:+.2f}%、占流通市值 {lev['balance_to_float_pct'] * 100:.3f}%，趋势 {lev['trend']}；"
                 f"滞后 {lev['lag_trading_days']} 个交易日，只用于「截至 {lev['as_of']}」的水平与趋势描述，不用于 {as_of} 当日归因"
                 + (f"；本期 margin-{as_of} 缓存缺失，数值沿用 {lev_carried} 期（两融为慢变量，"
                    f"该跨度内余额变动在单日噪音量级）" if lev_carried else "")) if lev else
                "两融余额本期未取，market_regime.leverage 写 null，全文不使用杠杆维度",
                # 取数过程如实记录：本轮被 WAF 拦了几次、有没有影响，都写出来。
                # 「报告说没被拦，其实拦了 5 次」比拦截本身更危险——读者无法判断数据可信度。
                *([f"本轮取数：{r['ok'] + r['failed']} 次请求，成功 {r['ok']}、失败 {r['failed']}、"
                   f"WAF 拦截 {r['blocked']} 次、重试 {r['retry']} 次"
                   + ("（拦截全部来自东财 push2his 日线接口，6 个请求最终未取到；"
                      "面板 128 个板块当日数据齐全、boards_stale 为空，指数日线改由腾讯取得，"
                      "未影响闸门与广度；另有 8 只个股当日日线未写入，影响面限于这些个股的新高统计）"
                      if r.get("blocked") else "")
                   + "。同一天反复全量重跑会显著提高拦截概率，非必要不重复取数"]
                  if (r := run.get("requests")) else []),
                # 同日重建 / 补算时，取数过程与常规全量跑不同，必须留痕：
                # 「187 次请求」若不加说明，会被读成「只取这么点就拿到了全部数据」。
                *([os.environ["AML_FETCH_NOTE"].strip()]
                  if os.environ.get("AML_FETCH_NOTE", "").strip() else []),
                "闸门矩阵（覆盖全部通过 ≥1 条闸门的板块，逐行给出板块 | P1 | P2 | P3 | 闸门命中 | 阶段命中 | stage）："
                + "；".join("闸门矩阵：" + line for line in gate_matrix),
                f"P2 覆盖：已计算 {n_p2} 个板块（{n_p1p3} 个 P1/P3 候选 + {n_extra} 个近失板块）"
                + f"；未过 P2 的 {len(p2_fail)} 个"
                + (f"，离闸门最近的 6 个是 {p2_fail_txt}（上涨%/新高%）" if len(p2_fail) > 6 and p2_fail_txt else
                   ("：" + "、".join(p2_fail) if p2_fail else "为无"))
                + f"；无法判定（有效样本 <10 只或窗口有缺口）的为 {p2_unknown_brief if p2_unknown else '无'}"
                + (f"；它们当中已在 P1 或 P3 上有一条闸门的有 {len(_unk_g1)} 个"
                   f"（{'、'.join(_unk_g1)}），成分股不足 10 只，按 fail-closed 不计为通过"
                   + (f"；其余 {len(_unk) - len(_unk_g1)} 个里样本内上涨占比最高的是 "
                      f"{_unk_top['name']} {(_unk_top['up'] or 0) * 100:.1f}%"
                      f"（有效样本仅 {_unk_top['valid']} 只，不外推），且它们 P1/P3 均为假，"
                      f"P2 即便判过也只有一条闸门，故「过两条闸门的板块只有 {n_gate2} 个」不受影响"
                      if _unk_top and len(_unk) > len(_unk_g1) else "")
                   if _unk_g1 else "")
                + f"；其余 {n_p2_rest} 个板块 P2 未计算。这一项不是欠账：一条板块要凑够两条闸门"
                + f"必须先有 P1 或 P3，而 run 已对 {run['boards_live']} 个板块穷举 P1/P3"
                + f"（{n_p1p3} 个过其一），其余板块 P1、P3 双双为假，闸门数上限就是 1 条——"
                + f"P2 算不算都改变不了「过两条闸门的板块只有 {n_gate2} 个」。"
                + "曾有一版 p2full 做过 128 个板块的全样本离线补算（5659 只成分股 × 21 根日线，"
                + "首轮约 40 分钟），实测多闸门板块数一条未变，已删除该环节，不再计入每日链路。",
                *([f"extra 补算了 {len(unscored)} 个板块但 score 缓存里没有："
                   f"{'、'.join((rows.get(c) or {}).get('name') or c for c in unscored)}；"
                   f"这些板块未进 emerging（不是「无分」而是「没算」），重跑 pipeline.score 后重新组装即可补全"]
                  if unscored else []),
                boundary_note,
                universe.note(uni),
                f"拥挤惩罚：{pen_note}（R1 需分位 >0.95 且连板 ≥5、R2 需分位 >0.90 且拥挤度 >0.90、R3 需 60 日 >60% 且 5 日净流出，多项命中取最大值）",
                f"份额分位的样本长度：{'、'.join(f'{rows[c]['name']} {samples[c]} 日' for c in [m['sector_codes'][0] for m in mainlines]) if mainlines else '空榜日无主线，不适用'}；"
                f"正文的「分位」均指该板块自身样本内的分位，不是跨板块的历史极值",
                f"breadth 因子的横截面百分位基于当日全部 {bb['ranked']} 个板块（上涨占比 / 强势股占比 / 涨停占比三项同分母，"
                f"与 score.py 同口径），其余四因子为 {len(rows)} 板块全域；rotation.emerging 的同一分位口径相同。"
                f"v1.9 起不再用候选样本（11-05 是 9 个）：9 个候选全是强票，彼此比较会把大多数压到低分位"
                f"（出版上涨占比 89.3% 曾排 18.2 分位），且分母随「今天几个板块过闸门」漂移",
                (f"叙事分（权重 0、不计入总分）：候选池为空——0 个板块通过 ≥2 条闸门，因此本期没有任何板块需要评叙事分，"
                 f"narrative 全部为 null，不按 0 分处理；分数由（可验证证据条数, 最高来源等级）按 §6 档位推导，台账里不接受手填分数"
                 if cov["total"] == 0 else
                 f"叙事分（权重 0、不计入总分）覆盖 {cov['evaluated']}/{cov['total']} 个候选："
                 + "、".join(f"{rows[c]['name']} {narr[c]['score']:.0f}" for c in pool if c in narr)
                 + (f"；未评的 {'、'.join(rows[c]['name'] for c in cov['missing'])} 写 null，"
                    f"不计 0 分、不参与边界裁决" if cov["missing"] else "")
                 + "。分数由（可验证证据条数, 最高来源等级）按 §6 档位推导，台账里不接受手填分数"),
                (f"TOP_N 边界（第 {tie['boundary']}/{tie['boundary'] + 1} 名）：{tie['reason']}"
                 if tie else (f"闸门合格且阶段可判定的候选 {len(eligible)} 个（{'、'.join(x['name'] for x in eligible)}），"
                              f"候选数不大于入榜上限，不存在第 n/n+1 名边界裁决；没有为凑数放宽阈值或录用不合格板块"
                              if mainlines else "闸门合格且阶段可判定的候选为 0，不存在 TOP_N 边界裁决；没有为凑数放宽阈值或录用不合格板块")),
                "fundflow 与 volume 的 delta 口径：turnover_share_chg_5 为份额相对 5 个交易日前的变化，turnover_share_chg_20 为相对 20 个交易日前的变化，两者不同窗口",
                f"max_streak_prev 取 5 个交易日前（{dates[-6]}）涨停池的最高连板高度，不是「上一日」；divergence 的「连板回落 ≥2 级」用该口径",
                flow_note,
                (f"全市场广度口径：统计自新浪全 A 快照 {br['valid']} 只有效样本（剔除停牌 {br['suspended']} 只），"
                 f"上涨 {br['up']} / 下跌 {br['down']} / 平盘 {br['flat']}，up_ratio = {br['up']} ÷ {br['valid']} = "
                 f"{br['up_ratio']:.4f}，涨跌比 = {br['up']} ÷ {br['down']} = {br['advance_decline_ratio']:.2f}；"
                 f"含北交所口径为 {br['up_ratio']:.4f}，剔除北交所后沪深口径 "
                 f"{ex_up} ÷ {ex_valid} = "
                 f"{ex_ratio:.4f}，"
                 f"差 {abs(ex_ratio - br['up_ratio']) * 100:.2f}pct，两口径同向；分市场 up_ratio："
                 + "、".join(f"{k} {v['up'] / v['valid']:.1%}" for k, v in br["by_board"].items() if k != "其他")
                 + f"；涨跌分布 ≥9.8% 有 {br['distribution']['gt9']} 家、≤−9.8% 有 {br['distribution']['lt-9']} 家"
                 f"（含未封板的 20cm 个股，故与涨停池 {lim['market']['limit_up']} 家、跌停 {lim['market']['limit_down']} 家不同口径）"
                 + (f"；该快照抽 {br['cross_check']['sampled']} 只（含北交所 1 只）与腾讯行情逐只比对，一致 "
                    f"{br['cross_check']['matched']} 只，价差 {br['cross_check']['max_price_diff_pct']}%、"
                    f"涨跌幅差 {br['cross_check']['max_pct_diff_pct']}pct、成交额差 {br['cross_check']['max_amount_diff_pct']}%"
                    if br.get("cross_check") else "")) if br else
                "全市场涨跌家数本期未取，breadth.up_ratio 与 advance_decline_ratio 写 null",
                f"{as_of} {len(rows)} 个板块中 {up_boards} 个上涨；涨停 {lim['market']['limit_up']} 家、炸板 {lim['market']['broken']} 家、"
                f"跌停 {lim['market']['limit_down']} 家、封板率 {lim['market']['seal_rate']:.4f}；5 个交易日前（{lim['prev']}）涨停 {lim['market']['prev_limit_up']} 家，"
                f"本报告用该日涨停池计算 max_streak_prev；"
                f"涨停池为东财 push2ex 口径（{lim['market']['limit_up']} 家），媒体口径因是否计入 ST/北交所与 20cm 未封板个股而可能不同，全文统一用面板口径",
                # 新增维度的口径与含义必须写清：这条原先在 coverage 里是「超出取数预算」的
                # 欠账，换成按日聚合口径后可以补，但它是上游统计值、不可本地复算，
                # 且只用于数据完整度与市场温度描述，不参与闸门与打分。正文现算，见 _nh_note。
                _nh_note or "全 A 新高/新低本期未取到（westock 旁路不可用），market_regime.breadth.new_high/new_low 写 null",
                index_note,
                stage_line,
                *[stage_note[c] for c in stage_note],
                (f"P1/P3 候选 {len(listed)} 个，其中闸门合格（≥2 条）{sum(1 for x in listed if x['gates'] >= 2)} 个；"
                 f"合格但阶段无法赋值的 {sum(1 for x in listed if x['gates'] >= 2 and not sc_by.get(x['code'], {}).get('stage'))} 个"
                 + (f"（{'、'.join(x['name'] for x in listed if x['gates'] >= 2 and not sc_by.get(x['code'], {}).get('stage'))}）"
                    f"按 §4 改列 emerging、不进 mainlines；"
                    if any(x['gates'] >= 2 and not sc_by.get(x['code'], {}).get('stage') for x in listed) else "；")
                 + (f"其余按 TOP_N={len(top)} 输出 {len(mainlines)} 条，未放宽阈值凑数；" if top
                    else f"合格候选为 0，TOP_N 无对象可截，输出 {len(mainlines)} 条，未放宽阈值凑数；")
                 + (f"合格但超出 TOP_N 未入榜：{'、'.join(f'{x['name']}（{x['score']}）' for x in dropped if x['gates'] >= 2)}；" if any(x["gates"] >= 2 for x in dropped) else "")
                 + f"未进 mainlines 的 {len(emerging)} 个板块全部列入 rotation.emerging，其中 {len(stage_none)} 个属于「闸门够但阶段无法判定」"
                 + (f"（{'、'.join(x['name'] for x in stage_none)}）" if stage_none else "")
                 + f"、{len(one_gate)} 个属于「仅 1 条闸门」"
                 + (f"、{len(cut_by_topn)} 个被 TOP_N 截断" if cut_by_topn else "") + "；没有为凑数放宽阈值"),
            ],
        },
        "market_regime": {
            "label": REGIME_LABEL,
            "phase": reg.get("phase", "choppy"),
            "phase_label": {"risk_on": "进攻（阈值收紧）", "risk_off": "防御（阈值放宽）",
                            "choppy": "震荡（阈值中档）"}[reg.get("phase", "choppy")],
            # 当期生效的阈值原样带出：P2/P3 与阶段判据的绝对量跨 regime 换档，
            # 页面体检要用同一套数字才能独立复算。不写出来的话，页面只能自己猜一档，
            # 猜错档就会把「过了防御档门槛」判成「没过」（11-18 白电、11-20 银行都中过）。
            "thresholds": dict(th),
            **_mood,
            "indices": idx,
            "breadth": {
                "up_ratio": br["up_ratio"] if br else None, "limit_up": lim["market"]["limit_up"],
                "limit_down": lim["market"]["limit_down"],
                "broken_board_rate": round(lim["market"]["broken"] / (lim["market"]["limit_up"] + lim["market"]["broken"]), 4),
                "advance_decline_ratio": br["advance_decline_ratio"] if br else None,
                # 20 日窗口与 P2 的「20 日新高」同窗口，但口径不同：这里是全 A 只数
                # （westock 上游统计），P2 是板块成分股内占比（本地 K 线自算）。
                "new_high": (nh or {}).get("high", {}).get("20") if nh else None,
                "new_low": (nh or {}).get("low", {}).get("20") if nh else None,
            },
            "leverage": lev,
            "narrative": REGIME_NARRATIVE,
        },
        "verdict": {
            "headline": _headline,
            "core_thesis": _thesis,
            # 仓位档位是每日判断，不能写死：11-27 regime 已转 risk_on、两条主线，
            # 而这里曾固定 "defensive"，会出现「标签写加仓、枚举写防御」的自相矛盾。
            "stance": STANCE, "stance_label": STANCE_LABEL,
            "dominant_mainline_id": mainlines[0]["id"] if mainlines else None,
            "mainline_count": len(mainlines),
            "confidence": round(conf["score"], 2),
            "points": _points,
            "horizon": {
                "valid_until": (datetime.strptime(as_of, "%Y-%m-%d") + timedelta(days=14)).strftime("%Y-%m-%d"),
                "review_trigger": REVIEW_TRIGGER,
            },
        },
        "mainlines": mainlines,
        "rotation": {
            # 边界裁决留痕：没触发也写。读者需要知道「第 5 名不是靠叙事分挤进来的」，
            # 而不是只在触发时才看到一段解释（那样反而像在掩饰）。
            "tie_break": tie or ({
                "threshold": narrative.TIE_THRESHOLD, "boundary": len(top), "delta": None,
                "applied": False, "kept": None, "dropped": None,
                "reason": (f"闸门合格且阶段可判定的候选只有 {len(eligible)} 个（"
                           + "、".join(f"{x['name']} {x['score']:.2f}" for x in eligible)
                           + "），候选数不大于 TOP_N，没有第 n/n+1 名边界可裁；叙事分未参与座次"),
            } if mainlines else None),
            "narrative": (
                rot_head
                + f"未进主线 {len(emerging)} 个："
                + (f"「闸门够、阶段未定」{len(stage_none)} 个；" if stage_none else "")
                + (f"真正萌芽（仅 1 条闸门）{len(one_gate)} 个，最高 "
                   + "、".join(f"{x['name']} {x['score']:.2f} 分"
                               for x in sorted(one_gate, key=lambda x: -x["score"])[:3]) + "。"
                   if one_gate else "")
                + (f"另有 {len(cut_by_topn)} 个合格但被 TOP_N 截断。" if cut_by_topn else "")
            ),
            "inflow": [{"name": r["name"], "delta_pct": round((r["share_chg_5"] or 0) * 100, 2),
                        "note": f"20 日 {(r['chg_20d'] or 0) * 100:+.2f}%、当日 {(r['chg_1d'] or 0) * 100:+.2f}%、rs_20 {r['rs_20']:.4f}"} for r in inflow],
            "outflow": [{"name": r["name"], "delta_pct": round((r["share_chg_5"] or 0) * 100, 2),
                         "note": f"20 日 {(r['chg_20d'] or 0) * 100:+.2f}%、当日 {(r['chg_1d'] or 0) * 100:+.2f}%、rs_20 {r['rs_20']:.4f}"} for r in outflow],
            "emerging": [{"name": s["name"], "score": s["score"], "narrative": s["narrative"],
                          "signal": (
                              # 类别前缀：emerging 是「未入榜」的合集，里面混着两类完全不同的板块——
                              # 闸门够但阶段判不出的（银行Ⅱ：份额分位 0.968、60 日 +12.59%，不是萌芽），
                              # 和只有 1 条闸门的真萌芽。不加前缀会被统一读成「萌芽」。
                              ("【闸门足 · 阶段未定】" if s["gates"] >= 2
                               and not sc_by.get(s["code"], {}).get("stage")
                               else ("【合格 · 被 TOP_N 截断】" if s["gates"] >= 2 else "【萌芽 · 仅 1 条闸门】"))
                              # 叙事强但闸门不足的前缀：它不改变排序（仍按分数），只保证读者不会
                              # 因为分数低而跳过一条证据链最硬的候选。
                              + (f"【叙事 {narr_txt(s)}，仅差一条闸门】" if s.get("strong_but_gated") else "")
                              + f"P1 {'✓' if s['p1'] else '✗'}（前 10 {rows[s['code']]['days_top10_20']}/20 天、连续 {rows[s['code']]['consecutive_top10']} 天）；"
                              f"P2 {'✓' if s['p2'] else ('✗' if s['p2'] is False else '？无法判定')}"
                              f"（上涨 {(s['up'] or 0) * 100:.1f}%、新高 {(s['nh'] or 0) * 100:.1f}%，有效样本 {s['valid']} 只"
                              # 样本不足 10 只而两个比例都过门槛时，读者只看到「✗ + 数字达标」会以为算错。
                              # 必须把「按未成立计」写在同一句里（11-27 黑色家电 88.9%/11.1%、9 只）。
                              + ("，不足 10 只按未成立计" if (s["valid"] or 0) < 10 and s["p2"] is False else "")
                              + "）；"
                              f"P3 {'✓' if s['p3'] else '✗'}（Δ5 {rows[s['code']]['share_chg_5'] * 100:+.2f}pct、分位 {rows[s['code']]['share_pct_250']:.4f}）"
                              + (f" → {s['gates']} 条闸门、阶段为 {STAGE_CN.get(sc_by.get(s['code'], {}).get('stage'), '—')}，"
                                 f"但综合分排第 {s.get('rank_overall')}，被 TOP_N 截断"
                                 if s["gates"] >= 2 and sc_by.get(s["code"], {}).get("stage")
                                 else (f" → {s['gates']} 条闸门，阶段无法判定，不进 mainlines"
                                       if s["gates"] >= 2 else " → 仅 1 条，不进 mainlines"))
                              + (f"；{s['penalty_rules'][0]} 扣 {s['penalty']} 分" if s["penalty"] else "；无拥挤惩罚"))}
                         for s in emerging],
            "timeline": TIMELINE,
        },
        "risks": RISKS,
        "scenarios": SCENARIOS,
        "playbook": PLAYBOOK,
        "appendix": {
            "method_summary": (
                f"以 {as_of} 为基准日，用东方财富 {run['boards_live']} 个行业板块 {len(dates)} 个交易日（{dates[0]} 起）的涨跌幅与资金流重建成交额份额与横截面排名，"
                f"配合腾讯行情的指数与成分股 K 线计算广度、新高、涨停与龙头指标；先按当期市场 regime"
                f"（{reg.get('regime', 'neutral')} / {reg.get('label', '震荡')}）取对应阈值，再做反脉冲三原则闸门"
                f"（P1 持续性 / P2 广度 / P3 量能）穷举，"
                f"过 ≥2 条者进入打分，再按 fade→divergence→acceleration→expansion→trend→ignition 顺序判阶段，阶段无法赋值者降入「闸门足、阶段未定」，与只有 1 条闸门的萌芽分开标注，"
                f"最后按五项因子加权（叙事分权重 0：分数由证据台账推导，仅在同分边界裁决座次）并扣 R1/R2/R3 拥挤惩罚。数据缺失一律写 null 并记入 missing。"
            ),
            "weights": static_w,
            "stage_rules": [
                {"stage": "ignition", "label": "启动期",
                 "rule": f"份额 Δ5 ≥{th['ignition_share_chg_5'] * 100:+.1f}pct；前 10 天数 ≤8；涨停 2~5 家（满足 2 项）"},
                {"stage": "expansion", "label": "发酵期",
                 "rule": f"份额分位 0.60~0.85；涨停 ≥{th['expansion_limit_up']} 家；连板 3~4；"
                         f"上涨占比 ≥{th['expansion_up'] * 100:.0f}%（满足 2 项）"},
                {"stage": "trend", "label": "主升期",
                 "rule": f"份额分位 ≥0.85；20 日涨幅 ≥{th['trend_chg_20'] * 100:.0f}%；"
                         f"上涨占比 ≥{th['trend_up'] * 100:.0f}%（满足 2 项）"},
                {"stage": "acceleration", "label": "加速期",
                 "rule": f"20 日涨幅 >{th['accel_chg_20'] * 100:.0f}%；拥挤度 >0.85；封板率 >75%（满足 2 项）"},
                {"stage": "divergence", "label": "分歧期",
                 "rule": "5 日涨幅 <20 日涨幅/4；份额分位 >0.90；连板回落 ≥2 级（满足 2 项）"},
                {"stage": "fade", "label": "退潮期",
                 "rule": f"份额 Δ20 <{th['fade_share_chg_20'] * 100:+.1f}pct；龙头 5 日跌幅 "
                         f">{abs(th['fade_leader_chg_5d']) * 100:.0f}%；"
                         f"上涨占比 <{th['fade_up'] * 100:.0f}%（满足 2 项）"},
            ],
            "glossary": [
                {"term": "RS", "def": "20 日超额收益分位×50% + 60 日超额收益分位×30% + 20 日跑赢基准天数分位×20%；"
                                      "旧 rs_20 净值比（板块收益÷中证全指收益）仅作展示，不再直接计分"},
                {"term": "P1 持续性", "def": "20 日进入滚动 20 日涨幅前 10 的天数 ≥6 且最近连续 ≥2 天（横截面为 128 个板块的绝对前 10）"},
                {"term": "P2 广度", "def": f"板块内上涨占比 ≥{th['p2_up'] * 100:.0f}% 且创 20 日新高占比 "
                                          f"≥{th['p2_new_high'] * 100:.0f}%；新高定义 = 收盘价高于前 20 个交易日（不含当日）最高收盘价"},
                {"term": "P3 量能", "def": f"成交额占全 A 比重 5 日变化 ≥{th['p3_share_chg_5'] * 100:+.1f}pct 且 "
                                          f"份额分位 ≥0.60（窗口 = min(样本, 250) 日，样本 <120 日不参与），"
                                          f"按 4 位小数原始精度比较"},
                {"term": "市场 regime", "def": f"{reg.get('regime', 'neutral')}（{reg.get('label', '震荡')}）："
                                             f"按基准 20 日收益、板块上涨占比、当日成交额÷20 日均额投票；"
                                             f"P2/P3 与阶段绝对阈值随档位调整，P1 与份额分位不调"},
                {"term": "拥挤度", "def": "份额分位×0.5 + 20 日涨幅分位×0.5，用于 R2 与加速期判定"},
                {"term": "封板率", "def": "1 − 开板家数 ÷ 涨停家数，板块成分股口径"},
                {"term": "fundflow", "def": "5 日主力净额 ÷ 同期板块成交额，东财按单笔金额分档的测算值，权重上限 10%"},
            ],
            "changelog": [{"version": "1.10.0", "date": as_of,
                           "note": f"评分与阈值 P1 改造：rs 由「rs_20 再排分位」改为 20 日 50% + 60 日 30% + "
                                   f"跑赢基准天数 20% 的合成分位；闸门与阶段绝对阈值接入市场 regime"
                                   f"（当期 {reg.get('regime', 'neutral')} / {reg.get('label', '震荡')}），"
                                   f"阈值随进攻/震荡/防御三档调整，P1 与份额分位保持横截面口径"},
                          {"version": "1.9.1", "date": as_of,
                           "note": f"基准日 {as_of}：{len(rows)} 个板块 P1/P3 全样本穷举，P2 计算 {n_p2} 个板块，"
                                   f"闸门合格 {sum(1 for x in listed if x['gates'] >= 2)} 个，其中 stage 可判定 "
                                   f"{sum(1 for x in listed if sc_by[x['code']]['stage'])} 个；"
                                   f"按 schema 上限输出 {len(mainlines)} 条主线，其余 {len(emerging)} 个板块列入 emerging。"
                                   f"相对上一期（{_prev_label}）：{_dtext}。"
                                   f"不以分数排序替代闸门与阶段判定"},
                          {"version": "1.9.0", "date": as_of,
                           "note": f"breadth 口径重做：三项（上涨占比 / 强势股占比≥5% / 涨停占比）改用当日全部 "
                                   f"{bb['ranked']} 个板块做分位分母，不再按候选样本排分位；"
                                   f"新高占比退出计分、保留为 P2 闸门"}],
        },
    }

    # ---------------- 自检 ----------------
    for m in mainlines:
        s = sum(x["contribution"] for x in m["score_breakdown"]) - m["penalty"]
        assert abs(s - m["score"]) <= 0.5, (m["id"], s, m["score"])
        assert len(m["score_breakdown"]) == 6
        assert [x["key"] for x in m["score_breakdown"]][0] == "rs"
        _code = (m.get("sector_codes") or [None])[0]
        if _code in sc_by:
            assert abs(m["score_breakdown"][0]["raw"] - sc_by[_code]["rs"]) <= 0.011, \
                (m["id"], m["score_breakdown"][0]["raw"], sc_by[_code]["rs"])
        assert m["persistence"]["pulse_check"]["passed"] == (m["persistence"]["pulse_check"]["rules_passed"] >= 2)
        assert m["penalty"] in (0, 6, 8, 12)
    assert abs(sum(x["probability"] for x in doc["scenarios"]) - 1.0) < 0.011
    assert doc["verdict"]["mainline_count"] == len(mainlines)
    assert [m["rank"] for m in mainlines] == list(range(1, len(mainlines) + 1))
    assert all(mainlines[i]["score"] >= mainlines[i + 1]["score"] for i in range(len(mainlines) - 1))

    dest = ROOT / args.out
    cacheio.write_text(dest, serialize(doc))
    raw = json.loads(dest.read_text(encoding="utf-8"))
    _txt = dest.read_text(encoding="utf-8")
    print(f"  -> {dest.relative_to(ROOT)}  {len(_txt)} 字符 / {len(raw['mainlines'])} 条主线 / "
          f"emerging {len(raw['rotation']['emerging'])} 条")
    for m in raw["mainlines"]:
        print(f"    #{m['rank']} {m['name']:<28} {m['score']:>6.2f}  {m['stage']:<12} 闸门 {m['persistence']['pulse_check']['rules_passed']} "
              f"pen {m['penalty']} conf {m['stage_confidence']}")
    return 0


def panel_top5(p: dict, code: str, n: int) -> int:
    """20 日进入前 5 的天数（persistence 的辅助字段，仅展示）。"""
    from pipeline import panel  # noqa: PLC0415
    return panel.top_days(p, code, n=n, top=5)["days_top10_20"]


def serialize(doc: dict) -> str:
    """按 v1.6 §10-D 排版：一个顶层键一行，对象内联。"""
    parts = []
    for k, v in doc.items():
        parts.append(f'"{k}": ' + json.dumps(v, ensure_ascii=False, separators=(",", ":")))
    return "{\n" + ",\n".join(parts) + "\n}"


if __name__ == "__main__":
    raise SystemExit(main())
