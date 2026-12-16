"""指数 PE 分位（iFinD 旁路）：结清「PE 分位」这条长期欠账。

## 这条欠账到底是什么

`data_quality.coverage` 里长期挂着一行 missing，记录文本是「板块 PE 250 日分位」，
但它的 `fallback` 写的是 `indices.pe_pct_250 全部写 null`——**名称与落点是错配的**：
真实对象是 `market_regime.indices[]` 里的六个宽基指数，不是 128 个板块。
本模块按真实落点（指数）补，并把 coverage 里的条目标签一并改正，不做「改名冒充已补」。

板块级估值分位仍未纳入必需输入，在 notes 里单列，不让它借这次改动悄悄消失。

## 口径：52 周，不是严格 250 交易日

iFinD「市盈率（PE，TTM）分位数」指标的 `indicators_params` 明示口径：
`起始交易日期 = 截止日 52 周前`、`截止交易日期 = 最新`。
52 周 ≈ 243~245 个交易日，与 250 交易日差约 2~3%，**不足以声称是 250 日分位**。
所以：

- 字段名沿用 `pe_pct_250`（schema 与历史产物的骨架不变，避免下游断档）；
- 一切对外表述统一写「近 52 周分位」，evidence / notes 必须带这个限定；
- 不把 52 周结果说成 250 交易日实测——这正是 prompt §7「样本不足要写明」的要求。

量纲：iFinD 返回 0~100 的百分数（上证 22.6537），本模块统一转 0~1（0.2265），
与 schema 里 `pe_pct_250: 0.63` 的量纲一致。转换只在这里做一次，下游不再除 100。

## 为什么不能让 pipeline 自己去取

iFinD 是 WorkBuddy 托管的 MCP connector，凭据是加密的 Authorization header，
本地 Python 无法直连，也不应该去解密。所以职责切成两半：

1. **取数**（agent 侧）：MCP 返回表格 → 落 `ifindpe-raw-<as_of>.json` 原始快照；
2. **转正**（本模块）：校验原始快照 → 转量纲 → 写 cacheio 规则的正式缓存。

没有原始快照就返回 None，build 层按 missing 记账。**fail-closed，不编数、不外推。**

## 沿用

指数 PE 分位是慢变量（单日变动通常 <1pct），偶发取数失败就把整块写 null 的代价
大于沿用误差。允许沿用最近一期，但必须记账：`coverage` 记 degraded 而非 full，
note 写明数据日与沿用期数，`lag_trading_days` 按当前 as_of 重算。上限 3 个交易日。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import cacheio

CACHE = Path(__file__).resolve().parent / "cache"
RULE = "ifindpe-v1"

# 口径标签：一切表述都带它，防止下游顺手写成「250 日」
WINDOW = "52w"
WINDOW_LABEL = "近 52 周"

# 报告骨架里要填 pe_pct_250 的六个指数（顺序同 build_v16 / build_report 的 idx 列表）
EXPECT = ("000001.SH", "399001.SZ", "399006.SZ", "000688.SH", "000985.CSI", "000922.CSI")

# 沿用上限：与两融同量级理由——慢变量，3 个交易日的漂移仍在噪音内，再长就写 null。
MAX_CARRY_LAG = 3


def raw_path(as_of: str) -> Path:
    return CACHE / f"ifindpe-raw-{as_of}.json"


def path(as_of: str) -> Path:
    return CACHE / f"indexpe-{as_of}.json"


# ---------------------------------------------------------------- 原始快照 → 正式缓存

def save_raw(as_of: str, items: list[dict], *, params: dict | None = None) -> Path:
    """保存 MCP 取到的原始行。`items` 每项含 code / name / pe / pct_pct（0~100）。

    这里只落原始事实，不做任何换算——换算在 `ingest` 里做，方便日后复核口径。
    """
    p = raw_path(as_of)
    cacheio.write_json(p, {
        "as_of": as_of,
        "source": "ifind-mcp get_security_indicators",
        "indicators_params": params or {},
        "items": items,
    })
    return p


def ingest(as_of: str, *, raw: Path | None = None) -> dict:
    """把原始快照转正成正式缓存：校验完整性 → 0~100 转 0~1 → 记 meta。

    六个指数缺任何一个都直接抛错，不用「有几个填几个」——半套数据填进
    indices 会让分位榜看起来完整、实际漏掉某一行，比整块 null 更难发现。
    """
    p = raw or raw_path(as_of)
    if not p.exists():
        raise FileNotFoundError(f"缺少 iFinD 原始快照：{p}")
    blob = json.loads(p.read_text(encoding="utf-8"))
    if blob.get("as_of") != as_of:
        raise ValueError(f"原始快照 as_of={blob.get('as_of')} 与目标 {as_of} 不一致")

    got: dict[str, dict] = {}
    for it in blob.get("items") or []:
        code = str(it.get("code") or "").strip()
        if code not in EXPECT:
            continue
        pct_pct = it.get("pct_pct")
        if pct_pct is None:
            continue
        got[code] = {
            "name": it.get("name"),
            "pe": it.get("pe"),
            "pct": round(float(pct_pct) / 100.0, 4),
            "pct_pct": round(float(pct_pct), 4),
        }

    missing = [c for c in EXPECT if c not in got]
    if missing:
        raise ValueError(f"iFinD 原始快照缺 {len(missing)} 个指数：{', '.join(missing)}")

    out = {
        "_meta": cacheio.make_meta(
            as_of, RULE,
            window=WINDOW, window_label=WINDOW_LABEL,
            source="ifind-mcp", raw=p.name,
            params=(blob.get("indicators_params") or {}).get("市盈率（PE，TTM）分位数"),
        ),
        "as_of": as_of,
        "window": WINDOW,
        "window_label": WINDOW_LABEL,
        "items": {c: got[c] for c in EXPECT},
    }
    cacheio.write_json(path(as_of), out)
    return out


# ---------------------------------------------------------------- 读取

def load(as_of: str) -> dict | None:
    """读当期正式缓存；规则号或 as_of 不符视为不可用（返回 None，不抛错）。"""
    p = path(as_of)
    if not p.exists():
        return None
    try:
        obj, _ = cacheio.read_json(p, "ifindpe", as_of=as_of, expect_rule=RULE)
    except (cacheio.CacheMismatch, ValueError, OSError):
        return None
    return obj


def load_carried(as_of: str, *, max_lag: int = MAX_CARRY_LAG,
                 cal: list[str] | None = None) -> tuple[dict | None, dict]:
    """读当期；缺失则沿用最近一期，并按当前 as_of 重算交易日滞后。

    返回 `(data, info)`，`info = {"carried_from": 期数|None, "lag": 交易日|None,
    "state": "full"|"degraded"|"missing"}`。
    """
    from .margin import _lag  # 复用同一套交易日历回退逻辑，避免两处口径分叉

    info: dict[str, Any] = {"carried_from": None, "lag": None, "state": "missing"}

    cur = load(as_of)
    if cur:
        info.update(lag=0, state="full")
        return cur, info

    cands = sorted(
        (q for q in CACHE.glob("indexpe-*.json")
         if q.stem.removeprefix("indexpe-") < as_of),
        key=lambda q: q.stem, reverse=True)

    for src in cands:
        try:
            obj, _ = cacheio.read_json(src, "ifindpe", expect_rule=RULE)
        except (cacheio.CacheMismatch, ValueError, OSError):
            continue
        data_as_of = obj.get("as_of") or src.stem.removeprefix("indexpe-")
        lag = _lag(as_of, data_as_of, cal)
        if lag is None or lag > max_lag:
            continue
        info.update(carried_from=data_as_of, lag=lag, state="degraded")
        return obj, info

    return None, info


# ---------------------------------------------------------------- 对外便捷接口

def pct_map(data: dict | None) -> dict[str, float]:
    """`{code: pct(0~1)}`，直接喂给 `indices[].pe_pct_250`。"""
    if not data:
        return {}
    return {c: v["pct"] for c, v in (data.get("items") or {}).items()
            if v.get("pct") is not None}


def evidence(data: dict | None, info: dict | None = None) -> str:
    """coverage 那一行的 evidence 文案。所有表述统一带「近 52 周」限定。"""
    if not data:
        return "iFinD PE 分位本期未取到（MCP 通道不可用或当日失败），无 3 个交易日内可沿用的缓存"
    info = info or {}
    n = len(data.get("items") or {})
    base = (f"iFinD「PE(TTM)分位数」{n} 个宽基指数，{WINDOW_LABEL}分位"
            f"（服务端口径 52 周≈243~245 个交易日，非严格 250 交易日）")
    if info.get("state") == "degraded":
        return (f"{base}；本期未取到，沿用 {data.get('as_of')} 缓存，"
                f"滞后 {info.get('lag')} 个交易日")
    return f"{base}；数据日 {data.get('as_of')}"


if __name__ == "__main__":  # pragma: no cover - 手工转正入口
    import argparse

    ap = argparse.ArgumentParser(description="把 iFinD 原始快照转正成正式缓存")
    ap.add_argument("as_of")
    a = ap.parse_args()
    out = ingest(a.as_of)
    print(f"已写入 {path(a.as_of)}：{len(out['items'])} 个指数")
    for c, v in out["items"].items():
        print(f"  {c:<12} {v['name']:<8} PE {v['pe']:>8}  分位 {v['pct']:.4f}")
