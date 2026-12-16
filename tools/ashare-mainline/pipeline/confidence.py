"""结论置信度的唯一实现：四项加权，不再手填。

    python -m pipeline.confidence --as-of 2026-11-12
    python -m pipeline.confidence --all

v1.11 之前 `meta.confidence` 与 `verdict.confidence` 是 build_v16.py 里写死的两个字面量
（10-30 的 0.74 一路手滑到 11-12 的 0.55），既没有公式也不引用任何数据。结果是「置信度
越来越低」只反映编辑当天的心情，而不是证据质量——同一份数据换个人写，数字就变了。

本模块把它拆成三项可复算的量（权重固定，改权重必须改版本号）：

    confidence = 0.60 × coverage          # data_quality.coverage，必输项的完整度
               + 0.2667 × 阶段可判定率     # 闸门合格且阶段已赋值 ÷ 闸门合格
               + 0.1333 × regime 一致性    # 三票（基准/广度/量能）的符号一致度

三个刻意的口径决定：

1. **v3 删掉了「P2 覆盖率」这一项（原权重 0.25）。** 它算的是「已算 P2 的板块 ÷ 全样本板块」，
   长期停在 0.12~0.18，等于给每一期结论无差别扣掉 0.20 分。2026-12-10 论证清楚：P2 只对
   P1/P3 候选与近失板块计算，其余板块 P1、P3 双双为假、闸门上限 1 条，P2 算不算都改变不了
   「过两条闸门的板块有几个」（全样本补算实测多闸门板块一条未变，该模块已删除）。
   一个永远扣分、又不随证据变化的项，只会把置信度压成常数，不再度量任何东西——
   剩下的三项重新归一化（0.45/0.20/0.10 → 0.60/0.2667/0.1333），保持相对比例不变。
   因此 v3 的分数与 v1.x 不可直接比大小，看数时先看版本号。
2. **阶段可判定率在「没有合格候选」时取 1.0。** 空集没有待判定项，按「没有未决事项」记满分；
   否则空榜日会因为「无阶段可判」被扣分，而它恰恰是判据不足以外的另一种确定性。
3. **空榜日不设固定档。** 曾考虑给 0 主线的日子一个写死的 0.85，但那等于把手填值换个名字
   放回来；上面的空集约定已经让空榜日拿到高阶段项，不需要额外常数。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "pipeline" / "cache"

CONF_RULE = "conf-v3"      # v3：删去 P2 覆盖率项（结构性上限，不度量证据质量），余三项归一化
WEIGHTS = {"coverage": 0.60, "stage": 0.2667, "regime": 0.1333}
TERM_LABEL = {
    "coverage": "必输项完整度 coverage",
    "stage": "阶段可判定率",
    "regime": "regime 一致性",
}


def regime_agreement(votes) -> float:
    """三票符号的一致度：全同向 1.0，两种符号 0.5，三种符号 0.0。

    票值为 +1 / 0 / −1。符号种类越多，说明基准、广度、量能三个维度在互相打架，
    当期 regime 的档位（进攻/震荡/防御）就越不可靠——11-12 是三票各一种（0 / −1 / +1），
    指数小跌、广度崩塌、成交额放大同时成立，一致度 0.0。
    """
    signs = set()
    for v in votes or ():
        v = v or 0
        signs.add(0 if v == 0 else (1 if v > 0 else -1))
    if not signs:
        return 0.0
    return max(0.0, 1.0 - (len(signs) - 1) / 2.0)


def stage_rate(n_need: int, n_done: int) -> float:
    """闸门合格且阶段已赋值 ÷ 闸门合格。合格数为 0 时按「没有未决事项」记 1.0。"""
    if n_need <= 0:
        return 1.0
    return max(0.0, min(1.0, n_done / n_need))


def compute(*, coverage: float, n_need_stage: int, n_stage: int, votes) -> dict:
    terms = {
        "coverage": round(float(coverage), 4),
        "stage": round(stage_rate(n_need_stage, n_stage), 4),
        "regime": round(regime_agreement(votes), 4),
    }
    score = sum(WEIGHTS[k] * terms[k] for k in WEIGHTS)
    return {
        "rule": CONF_RULE,
        "score": round(score, 4),
        "terms": terms,
        "weights": dict(WEIGHTS),
        "inputs": {"n_need_stage": n_need_stage, "n_stage": n_stage},
    }


def from_caches(as_of: str) -> dict:
    """从当日缓存复算，用于回填与自查。缺任一缓存即报错，不猜。"""
    def load(kind: str) -> dict:
        p = CACHE / f"{kind}-{as_of}.json"
        if not p.exists():
            raise FileNotFoundError(f"缺少 {p.name}，无法复算 {as_of} 的置信度")
        return json.loads(p.read_text(encoding="utf-8"))

    run, sc = load("run"), load("score")
    rep = json.loads((ROOT / f"aml-{as_of.replace('-', '')}-v16.json").read_text(encoding="utf-8"))
    need = [r for r in sc["rows"] if (r.get("gates") or 0) >= 2]
    return compute(
        coverage=rep["data_quality"]["coverage"],
        n_need_stage=len(need),
        n_stage=sum(1 for r in need if r.get("stage")),
        votes=(run.get("regime") or {}).get("vote_detail", {}).values(),
    )


def detail_line(res: dict) -> str:
    """写进 data_quality.notes 的一行账：每一项的取值与乘数都摊开。"""
    t, w = res["terms"], res["weights"]
    parts = " + ".join(f"{w[k]:.4f}×{TERM_LABEL[k]} {t[k]:.4f}" for k in
                       ("coverage", "stage", "regime"))
    return f"结论置信度 {res['score']:.2f} = {parts}（口径 {res.get('rule', CONF_RULE)}，"\
           f"已删去 P2 覆盖率项；与 v1.x 的数不可直接比大小）"


def main() -> int:
    ap = argparse.ArgumentParser(description="复算结论置信度")
    ap.add_argument("--as-of")
    ap.add_argument("--all", action="store_true", help="回填全部有缓存的期次，并与当时记录值对比")
    a = ap.parse_args()

    if a.all:
        rows = []
        for p in sorted(CACHE.glob("run-*.json")):
            d = p.stem.split("-", 1)[1]
            rep = ROOT / f"aml-{d.replace('-', '')}-v16.json"
            if not rep.exists():
                continue
            try:
                res = from_caches(d)
            except FileNotFoundError as e:
                print(f"  {d}  跳过：{e}")
                continue
            old = json.loads(rep.read_text(encoding="utf-8"))["verdict"]["confidence"]
            rows.append((d, old, res["score"], res["terms"]))
        print(f"{'期次':<12}{'原记录':>7}{'复算':>7}{'coverage':>10}{'stage':>8}{'regime':>8}")
        for d, old, new, t in rows:
            print(f"{d:<12}{old:>7.2f}{new:>7.2f}{t['coverage']:>10.4f}"
                  f"{t['stage']:>8.4f}{t['regime']:>8.4f}")
        return 0

    if not a.as_of:
        ap.error("需要 --as-of 或 --all")
    res = from_caches(a.as_of)
    print(json.dumps(res, ensure_ascii=False, indent=1))
    print(detail_line(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
