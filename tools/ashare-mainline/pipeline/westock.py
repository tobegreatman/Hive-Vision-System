"""westock CLI 旁路：补必需输入里唯一可补的一条，并给板块日线做 failover。

## 为什么要有这一层

`data_quality.coverage` 里长期挂着两条「真实可改进的欠账」：全 A 创新高/新低家数、
板块 PE 250 日分位。前者原先的写法是「需 5000+ 只个股日线，超出单期取数预算」——
这句话本身是对的（自建库要 5000 条 K 线），但外面已有现成的按日聚合口径，
预算论证就不成立了。与其让分母一直挂一条能补的欠账，不如补掉它。

本模块只做两件事，都不动主口径：

1. `market_updown()`：取全 A 5/10/20/60/120/250 日新高/新低家数（`market-overview
   --type updown`）。这条只填 `data_quality` 与 `market_regime.breadth.new_high/new_low`，
   **不进 score**——闸门、阶段、分数一个数都不改。
2. `board_kline()`：板块日线（成交额 + 收盘）。push2his 被 WAF 拦掉时用它兜底，
   面板会把这一行标 `amount_src="westock"`，覆盖率按「降级」记账，读者能看出这一格
   换了源。**不替换 push2his 的主口径**：两个源的板块涨跌幅加权方式不同
   （2026-12-09 银行：东财 −0.02% / 申万 −0.09%），混着用会让 298 日面板的
   份额分位漂移。只在真值缺失时补洞。

## 为什么不能全量替换

- 板块不是同一套：westock 是申万口径（124 个二级 + 31 个一级），我们是东财 128 个
  BK 板块，按名称精确匹配 + 去 Ⅱ/Ⅲ 后缀能对上 121 个，剩下 7 个（油气开采Ⅱ、体育Ⅱ、
  旅游零售Ⅱ、农业综合Ⅱ、林业Ⅱ、医疗美容、其他家电Ⅱ）对不上，**宁可留空走反推**，
  不做模糊匹配——对错了会把别家板块的成交额写进这一格。
- `sector ranking --date` 是空参数（12-01 / 12-04 / 12-09 三次调用返回同一组数），
  所以榜单里的 `upCount` 只能当日用，不能回补历史。
- `sector valuation` 的逐日序列只回溯到 2026-06-24（约 120 个交易日），
  自算 250 日 PE 分位不可能，那条欠账留在 missing 里。

## CLI 位置

`westock` 通常不在 PATH：setup 脚本在 Windows 上反复卡在「重命名被占用」，
只留下 `~/.local/bin/westock.exe.new-*` 残件，真正的可执行文件在
`~/.westock/channels/workbuddy/bin/`。所以这里按固定候选路径找，不猜、不 `find /`。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from . import cacheio

CACHE = Path(__file__).resolve().parent / "cache"
WS_RULE = "westock-v1"

# 单次调用的默认超时：实测单命令 1.5~2.5 秒，给到 90 秒只为兜住网络抖动。
DEFAULT_TIMEOUT = 90.0

# 板块名称归一：我们的板块名带 Ⅱ/Ⅲ 后缀（银行Ⅱ），申万一/二级有的不带。
_SUFFIXES = ("Ⅲ", "Ⅱ", "行业")

_BIN_CANDIDATES = (
    Path.home() / ".westock" / "channels" / "workbuddy" / "bin" / "westock.exe",
    Path.home() / ".westock" / "channels" / "workbuddy" / "bin" / "westock",
    Path.home() / ".local" / "bin" / "westock.exe",
    Path.home() / ".local" / "bin" / "westock",
)


class Unavailable(RuntimeError):
    """CLI 不可用（未安装 / 无执行权限 / 超时）。旁路数据，调用方应当降级而不是中止。"""


def find_bin() -> str | None:
    env = os.environ.get("WESTOCK_BIN")
    if env and Path(env).exists():
        return env
    for p in _BIN_CANDIDATES:
        if p.exists():
            return str(p)
    return shutil.which("westock")


def available() -> bool:
    return find_bin() is not None


def _run(argv: list[str], timeout: float = DEFAULT_TIMEOUT) -> str:
    bin_ = find_bin()
    if not bin_:
        raise Unavailable("westock CLI 未找到（候选路径均不存在，PATH 里也没有）")
    try:
        r = subprocess.run([bin_, *argv], capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise Unavailable(f"westock {' '.join(argv[:2])} 超时 {timeout:.0f}s") from e
    out = (r.stdout or b"").decode("utf-8", "replace")
    err = (r.stderr or b"").decode("utf-8", "replace").strip()
    # CLI 的业务错误走 stdout（如「查询策略选股失败：...」），不是非零退出码，
    # 所以不能只看 returncode。
    if r.returncode != 0 or not out.strip():
        raise Unavailable(f"westock {' '.join(argv[:2])} 失败 rc={r.returncode}：{err or out[:160]}")
    if out.lstrip().startswith("错误") or "失败：" in out[:200]:
        raise Unavailable(f"westock {' '.join(argv[:2])}：{out.strip().splitlines()[0][:160]}")
    return out


def _table(text: str) -> tuple[list[str], list[dict[str, str]]]:
    """取输出里的第一张 markdown 表。返回 (表头, 行字典列表)。

    CLI 的表都是 `| a | b |` 形式，首行表头、次行分隔。批量命令会输出多张表
    （每标的一张），这里只取第一张——本模块用到的两个命令都只返回一张。
    """
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip().startswith("|")]
    if len(lines) < 2:
        raise Unavailable(f"westock 输出里没有表：{text.strip()[:120]}")
    def cells(ln: str) -> list[str]:
        return [c.strip() for c in ln.strip().strip("|").split("|")]
    header = cells(lines[0])
    rows: list[dict[str, str]] = []
    for ln in lines[1:]:
        cs = cells(ln)
        if all(set(c) <= {"-", ":"} and c for c in cs):
            continue          # 分隔行
        if len(cs) < len(header):
            cs += [""] * (len(header) - len(cs))
        rows.append(dict(zip(header, cs)))
    return header, rows


def _num(s: Any) -> float | None:
    try:
        return float(str(s).replace(",", ""))
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- 全 A 新高/新低

def updown_path(as_of: str) -> Path:
    return CACHE / f"ws-updown-{as_of}.json"


def _extract_date(text: str) -> str | None:
    """把 `> 数据日期 `2026-12-09` · 字段 23 个` 这类抬头里的日期抠出来。"""
    for ln in text.splitlines():
        if "数据日期" in ln:
            for tok in ln.replace("`", " ").split():
                if len(tok) == 10 and tok[4] == "-" and tok[7] == "-":
                    return tok
    return None


def market_updown(as_of: str, *, timeout: float = DEFAULT_TIMEOUT) -> dict:
    """全 A 新高/新低家数（六个窗口）。

    返回 {"as_of_actual", "indicators", "high", "low"}：
    `high`/`low` 是 {"5": 802, "20": 263, ...} 的窗口字典，键为交易日数。
    日期对不上（非交易日、上游只给最新）时不做任何「就近取数」的兜底——
    宁可抛 Unavailable 让上游记 missing，也不要把别的日子的新高数写成今天的。
    """
    text = _run(["market-overview", "--type", "updown", "--date", as_of], timeout)
    actual = _extract_date(text) or as_of
    if actual != as_of:
        raise Unavailable(f"westock updown 返回日期 {actual} ≠ {as_of}")
    _, rows = _table(text)
    ind = {r.get("indicator", ""): _num(r.get("value")) for r in rows}
    high, low = {}, {}
    for k, v in ind.items():
        if k.endswith("日新高个股数"):
            high[k[3:-len("日新高个股数")]] = v
        elif k.endswith("日新低个股数"):
            low[k[3:-len("日新低个股数")]] = v
    if not high or not low:
        raise Unavailable("westock updown 字段解析失败（没找到「N 日新高/新低个股数」）")
    return {
        "as_of_actual": actual,
        "indicators": ind,
        # 窗口键统一成 "5"/"10"/"20"/"60"/"120"/"250"，与正文引用口径一致
        "high": {w: int(v) if v is not None else None for w, v in high.items()},
        "low": {w: int(v) if v is not None else None for w, v in low.items()},
    }


def breadth_diff(local: dict, updown: dict | None) -> dict | None:
    """本地全 A 快照统计 vs westock 全 A 口径的涨跌家数比对——**全样本，不抽样**。

    与 `breadth.verify_against_tencent` 是两层不同的校验，别混：
    - 腾讯抽样校验的是「我们抓的快照字段对不对」（逐只比现价/涨幅/成交额）；
    - 这里校验的是「把 5500 多只汇总成涨跌家数这一步对不对」（比聚合结果）。
    前者差一只就说明抓数有问题，后者差几只只说明样本收录不同源——性质完全不同。

    为什么要全样本比对：原先只「抽 17 只」核对，等于只验证了样本的千分之三，
    无法排除整块样本缺失。westock 的 updown 是另一个独立聚合（同花顺口径），
    与本地同法（收盘价 vs 昨收）但样本不同，正好用来验全集。

    阈值：上涨家数差 ≤20 只、总数差 ≤1% 才算一致。涨跌家数是结论性口径，
    差几十只就意味着两边对「哪些股票算在样本里」判断不同，不能记账成「已核对」。

    返回 `{"ws": {...}, "local": {...}, "diff": {...}, "consistent": bool}`；
    `updown` 缺失或字段不全时返回 None——调用方按未核对处理，不降级成「大概对」。
    """
    if not updown:
        return None
    ind = updown.get("indicators") or {}

    def _cnt(key: str) -> int | None:
        v = ind.get(key)
        return int(v) if isinstance(v, (int, float)) else None

    wu, wd, wf, wt = (_cnt("A股上涨股票数"), _cnt("A股下跌股票数"),
                      _cnt("A股平盘股票数"), _cnt("A股股票数"))
    lu, lv = local.get("up"), local.get("valid")
    if wu is None or wt is None or not wt or lu is None or not lv:
        return None

    d_up = int(lu) - wu
    d_total = int(lv) - wt
    pct_total = d_total / wt * 100.0
    local_ratio = local.get("up_ratio")
    ws_ratio = wu / wt
    d_ratio = (local_ratio - ws_ratio) * 100.0 if local_ratio is not None else None

    consistent = abs(d_up) <= 20 and abs(pct_total) <= 1.0
    return {
        "ws": {"up": wu, "down": wd, "flat": wf, "total": wt,
               "up_ratio": round(ws_ratio, 4)},
        "local": {"up": int(lu), "valid": int(lv),
                  "up_ratio": local_ratio},
        "diff": {"up": d_up, "total": d_total,
                 "total_pct": round(pct_total, 2),
                 "ratio_pct": round(d_ratio, 2) if d_ratio is not None else None},
        "consistent": consistent,
        "threshold": {"up_abs": 20, "total_pct": 1.0},
    }


def save_updown(as_of: str, data: dict) -> Path:
    p = updown_path(as_of)
    obj = {"_meta": cacheio.make_meta(as_of, WS_RULE, cmd="market-overview --type updown"),
           **data}
    cacheio.write_json(p, obj)
    return p


def load_updown(as_of: str) -> dict | None:
    p = updown_path(as_of)
    if not p.exists():
        return None
    try:
        obj, warns = cacheio.read_json(p, "ws-updown", as_of=as_of)
    except (cacheio.CacheMismatch, ValueError, OSError):
        return None
    cacheio.warn(warns)
    return obj


# ---------------------------------------------------------------- 涨跌分布（交叉校验）

def changedist_path(as_of: str) -> Path:
    return CACHE / f"ws-changedist-{as_of}.json"


def changedist(timeout: float = DEFAULT_TIMEOUT) -> dict:
    """全市场涨跌分布（含涨停/跌停/停牌家数与两市成交额）。

    **只用于交叉校验涨跌家数，不替换本地统计**：实测 2026-12-09 上涨 1024 / 下跌 4463 /
    平盘 96 / 停牌 3 与新浪全 A 快照逐位一致，但涨停 55 vs 东财 53、跌停 12 vs 7、
    两市成交额 14218.22 亿 vs 面板 14312.5 亿——三家口径各差一点，混用会让
    「涨停家数」这类整数指标在报告里前后不一致。

    `--date` 参数被上游忽略（传 12-01 仍返回当日数），所以调用方必须自己保证
    只有「当期 = 最新已收盘交易日」时才取，回溯历史日不要调。
    """
    import re
    text = _run(["changedist"], timeout)
    _, rows = _table(text)
    if not rows:
        raise Unavailable("westock changedist 表为空")
    r = rows[0]
    m = re.search(r"两市成交额：([\d.]+)\s*亿", text)
    return {
        "up": int(_num(r.get("upCount")) or 0),
        "down": int(_num(r.get("downCount")) or 0),
        "flat": int(_num(r.get("flatCount")) or 0),
        "suspended": int(_num(r.get("suspensionCount")) or 0),
        "limit_up": int(_num(r.get("upLimitCount")) or 0),
        "limit_down": int(_num(r.get("downLimitCount")) or 0),
        "amount_yi": _num(m.group(1)) if m else None,
    }


def save_changedist(as_of: str, data: dict) -> Path:
    p = changedist_path(as_of)
    cacheio.write_json(p, {"_meta": cacheio.make_meta(as_of, WS_RULE, cmd="changedist"),
                           **data})
    return p


def load_changedist(as_of: str) -> dict | None:
    p = changedist_path(as_of)
    if not p.exists():
        return None
    try:
        obj, _ = cacheio.read_json(p, "ws-changedist", as_of=as_of)
    except (cacheio.CacheMismatch, ValueError, OSError):
        return None
    return obj


# ---------------------------------------------------------------- 板块映射

BOARD_MAP_PATH = CACHE / "ws-board-map.json"


def _norm_name(n: str) -> str:
    for s in _SUFFIXES:
        if n.endswith(s):
            return n[: -len(s)]
    return n


def build_board_map(names: dict[str, str], *, refresh: bool = False) -> dict[str, str]:
    """东财 BK 代码 → 申万 pt 代码。names = {BK: 板块名}。

    只做「精确名 → 去 Ⅱ/Ⅲ/行业后缀」两级匹配，匹配不上就留空。模糊匹配会
    把概念板块的成交额写进行业板块，量级完全不对，宁可漏。
    """
    if BOARD_MAP_PATH.exists() and not refresh:
        try:
            obj = json.loads(BOARD_MAP_PATH.read_text(encoding="utf-8"))
            return dict(obj.get("map") or {})
        except (OSError, ValueError):
            pass
    lex: dict[str, str] = {}
    for kind in ("industry", "sw1"):
        try:
            text = _run(["sector", "ranking", "--kind", kind, "--limit", "200"])
        except Unavailable:
            continue
        _, rows = _table(text)
        for r in rows:
            code, name = r.get("code", ""), r.get("name", "")
            if code and name:
                lex.setdefault(name, code)
    if not lex:
        raise Unavailable("板块清单取不到（industry / sw1 均失败）")
    out, miss = {}, []
    for bk, name in names.items():
        code = lex.get(name) or lex.get(_norm_name(name))
        if code:
            out[bk] = code
        else:
            miss.append(name)
    payload = {"_meta": {"rule_version": WS_RULE, "kind": "board-map",
                         "matched": len(out), "unmatched": miss},
               "map": out}
    BOARD_MAP_PATH.parent.mkdir(parents=True, exist_ok=True)
    BOARD_MAP_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


# ---------------------------------------------------------------- 板块日线

def board_kline(pt_code: str, as_of: str, *, limit: int = 400,
                timeout: float = DEFAULT_TIMEOUT) -> dict[str, dict]:
    """单板块日线，返回 {日期: {close, amount, pct}}（amount 单位：元）。

    `--end` 卡在 as_of，杜绝回溯历史日时读到 as_of 之后的行（push2his 那条路径
    栽过这个坑：上游过滤只有下限，面板会把未来数据算进分位）。
    """
    text = _run(["kline", pt_code, "--period", "day", "--limit", str(limit),
                 "--end", as_of], timeout)
    _, rows = _table(text)
    out: dict[str, dict] = {}
    for r in rows:
        d = r.get("date", "")
        if not d or d > as_of:
            continue
        amt = _num(r.get("amount"))
        close = _num(r.get("last"))
        if not amt or amt <= 0 or close is None:
            continue
        out[d] = {"close": close, "amount": amt, "pct": _num(r.get("change_pct"))}
    return out


def version() -> dict:
    text = _run(["version", "--json"], timeout=30)
    try:
        return json.loads(text.strip().splitlines()[0])
    except ValueError:
        return {"raw": text.strip()[:200]}


def main() -> int:
    import argparse
    import sys
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    ap = argparse.ArgumentParser(description="westock 旁路：取全 A 新高/新低、验板块映射")
    ap.add_argument("--as-of", required=True)
    ap.add_argument("--fetch", action="store_true", help="取全 A 新高/新低并落缓存")
    ap.add_argument("--verify-map", action="store_true", help="建/查板块映射并报未命中")
    args = ap.parse_args()

    if not available():
        print("westock CLI 不可用：候选路径与 PATH 都没有")
        return 2
    print(f"westock {version().get('version', '?')} | {find_bin()}")
    if args.fetch:
        try:
            d = market_updown(args.as_of)
        except Unavailable as e:
            print(f"  ✗ 新高/新低未取到：{e}")
            return 3
        p = save_updown(args.as_of, d)
        print(f"  全 A 新高（日）：" + " / ".join(f"{w}日 {n}" for w, n in
                                              sorted(d["high"].items(), key=lambda x: int(x[0]))))
        print(f"  全 A 新低（日）：" + " / ".join(f"{w}日 {n}" for w, n in
                                              sorted(d["low"].items(), key=lambda x: int(x[0]))))
        print(f"  -> {p.name}")
    if args.verify_map:
        fac_p = CACHE / f"factors-{args.as_of}.json"
        fac = json.loads(fac_p.read_text(encoding="utf-8"))
        names = {v["code"]: v["name"] for v in fac["rows"].values()}
        m = build_board_map(names, refresh=True)
        print(f"  映射 {len(m)}/{len(names)} 个板块")
        miss = [n for c, n in names.items() if c not in m]
        if miss:
            print(f"  未命中（走反推兜底）：{'、'.join(miss)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
