# -*- coding: utf-8 -*-
"""批量回测统计 —— 从单票个案走向策略层面的统计验证。

对一批股票跑同一套双策略回测，汇总：
  1. 两套策略的收益/回撤/胜率分布与中位数
  2. 胜出率：跑赢买入持有、收益为正的股票占比
  3. 配对显著性检验（t 检验 + 符号检验），回答"是否只是运气"
  4. 徐翔八诀相位前瞻归因：某相位出现后 5/10 日的实际收益，
     直接检验八诀各相位是否具有方向性预测意义
  5. 个股明细，便于逐票复核

统计口径与 backtest.run() 完全一致（无前视、T+1 开盘成交、含费用）。
仅在样本层面做聚合，不预测个股未来表现，不构成投资建议。
"""
import json
import math
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from backtest import run as run_backtest
from data_source import get_daily, get_daily_sina

PHASES = ("建仓", "吸筹", "拉升前", "洗盘", "风险", "诱多", "派发", "派发警惕", "情绪顶")

_CACHE = {}
_CACHE_TTL = 1800      # 30分钟
_CACHE_MAX = 8

# 东财快照临时不可用时的一键样本池（主流宽基/行业龙头，仅作兜底示例）
FALLBACK_POOL = [
    "600519", "000858", "000333", "002415", "601318", "600036", "601166", "600030",
    "601899", "600900", "600276", "601012", "002594", "300750", "002460", "002230",
    "000001", "600000", "600887", "601288", "601398", "600028", "600104", "601668",
    "000725", "002304", "600690", "000651", "000063", "002352", "300059", "601857",
]


def resolve_codes(raw=None, pool=0):
    """解析股票代码来源：自定义输入优先，其次全市场活跃池，最后内置示例池。"""
    import re
    out, seen = [], set()
    if isinstance(raw, list):
        items = raw
    else:
        items = re.split(r"[,，\s;；]+", str(raw or "").strip())
    for x in items:
        m = re.search(r"(\d{6})", str(x))
        if not m:
            continue
        c = m.group(1)
        if c not in seen:
            seen.add(c)
            out.append((c, c))
    if out:
        return out[:300], "custom"

    if pool:
        try:
            from scanner import market_snapshot, prefilter
            picks = prefilter(market_snapshot(), pool=int(pool))
            if picks:
                return [(x["code"], x["name"]) for x in picks], "market"
        except Exception as e:
            print("market pool unavailable: %s" % e)
        n = min(int(pool), len(FALLBACK_POOL))
        return [(c, c) for c in FALLBACK_POOL[:n]], "fallback"
    return [], "empty"


# ---------- 显著性检验（纯 Python，不依赖 scipy） ----------
def _betacf(a, b, x):
    """正则化不完全beta函数的连分数展开（Numerical Recipes）。"""
    MAXIT, EPS, FPMIN = 200, 3e-12, 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < FPMIN:
        d = FPMIN
    d = 1.0 / d
    h = d
    for m in range(1, MAXIT + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < FPMIN:
            d = FPMIN
        c = 1.0 + aa / c
        if abs(c) < FPMIN:
            c = FPMIN
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < FPMIN:
            d = FPMIN
        c = 1.0 + aa / c
        if abs(c) < FPMIN:
            c = FPMIN
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < EPS:
            break
    return h


def _betai(a, b, x):
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    bt = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
                  + a * math.log(x) + b * math.log(1.0 - x))
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def paired_t(values):
    """配对样本 t 检验（H0: 均值=0），返回 (t, 双尾p)。"""
    xs = [float(v) for v in values if v is not None]
    n = len(xs)
    if n < 2:
        return None, None
    mean = sum(xs) / n
    var = sum((v - mean) ** 2 for v in xs) / (n - 1)
    if var <= 0:
        # 所有样本完全相同：避免 inf 进入 JSON（浏览器 JSON.parse 不接受 Infinity）
        return (0.0, 1.0) if mean == 0 else (1e9, 0.0)
    t = mean / math.sqrt(var / n)
    p = _betai((n - 1) / 2.0, 0.5, (n - 1) / ((n - 1) + t * t))
    return round(t, 3), round(p, 4)


def sign_test(values):
    """符号检验（H0: 正负各半），精确二项分布双尾 p。"""
    xs = [float(v) for v in values if v is not None and v != 0]
    n = len(xs)
    if n < 1:
        return None, None
    positive = sum(1 for v in xs if v > 0)
    k = min(positive, n - positive)  # 双尾检验取较小一侧，但返回真实正号数供展示
    p = 2.0 * sum(math.comb(n, i) for i in range(k + 1)) * (0.5 ** n)
    return positive, round(min(1.0, p), 4)


# ---------- 单票计算 ----------
def phase_forward(rows, phases, hold=5, cooldown=5):
    """相位前瞻归因：T日收盘看到相位 P → T+1买入 → 持有 hold 日后卖出。

    同一相位内 cooldown 根只取一次，避免连续同相位重复计数。
    返回 {phase: [收益率%, ...]}。
    """
    closes = [r["close"] for r in rows]
    n = len(rows)
    out = {p: [] for p in PHASES}
    last = {p: -999 for p in PHASES}
    for i in range(n - 1):
        p = phases[i] if i < len(phases) else None
        if p not in out or i - last[p] < cooldown:
            continue
        j = i + 1 + hold
        if j >= n or closes[i + 1] <= 0:
            continue
        out[p].append((closes[j] / closes[i + 1] - 1) * 100)
        last[p] = i
    return out


def _one(code, name, count, cash, cooldown, min_bars):
    """进程池 worker：单票精简回测 + 相位归因。"""
    try:
        # 新浪日线优先：腾讯接口在批量并发下会触发限频（3次重试+东财退避），
        # 单票耗时从 0.1s 飙到 1.5s；新浪对并发友好，与全市场扫描同策略。
        rows = get_daily_sina(code, count)
        if not rows:
            rows = get_daily(code, count)
        if not rows or len(rows) < min_bars + 5:
            return None
        r = run_backtest(code, rows, init_cash=cash, cooldown=cooldown,
                         min_bars=min_bars, detail=False)
        if "error" in r:
            return None
        seq = r.get("phase_seq") or []
        f5 = phase_forward(rows, seq, hold=5, cooldown=cooldown)
        f10 = phase_forward(rows, seq, hold=10, cooldown=cooldown)
        return {
            "code": code, "name": name or code,
            "bars": len(rows), "start": r["start"], "end": r["end"],
            "phase": seq[-1] if seq else "无明确相位",
            "original": r["strategy_original"],
            "xuxiang": r["strategy_xuxiang"],
            "signals": len(r["signals"]),
            "f5": f5, "f10": f10,
        }
    except Exception:
        return None


def _one_args(args):
    return _one(*args)


# ---------- 汇总统计 ----------
def _quantiles(xs):
    if not xs:
        return {}
    s = sorted(xs)

    def q(p):
        idx = p * (len(s) - 1)
        lo = int(idx)
        hi = min(lo + 1, len(s) - 1)
        return round(s[lo] + (s[hi] - s[lo]) * (idx - lo), 2)

    return {"p10": q(0.1), "p25": q(0.25), "p50": q(0.5),
            "p75": q(0.75), "p90": q(0.9)}


def _strategy_stats(records, key):
    rets = [r[key]["total_return"] for r in records]
    exc = [r[key]["excess_return"] for r in records]
    t, p = paired_t(exc)
    k, sp = sign_test(exc)
    n = len(records)
    return {
        "n": n,
        "avg_return": round(statistics.mean(rets), 2),
        "median_return": round(statistics.median(rets), 2),
        "return_quantiles": _quantiles(rets),
        "avg_excess": round(statistics.mean(exc), 2),
        "median_excess": round(statistics.median(exc), 2),
        "excess_quantiles": _quantiles(exc),
        "win_vs_bh": round(sum(1 for v in exc if v > 0) / n * 100, 1),
        "win_positive": round(sum(1 for v in rets if v > 0) / n * 100, 1),
        "avg_mdd": round(statistics.mean(r[key]["max_drawdown"] for r in records), 2),
        "avg_trades": round(statistics.mean(r[key]["trade_count"] for r in records), 1),
        "avg_winrate": round(statistics.mean(r[key]["win_rate"] for r in records), 1),
        "avg_plratio": round(statistics.mean(r[key]["pl_ratio"] for r in records), 2),
        "t_stat": t, "p_value": p,
        "sign_pos": k, "sign_p": sp,
    }


def _phase_stats(records):
    out = {}
    for p in PHASES:
        xs5 = [v for r in records for v in r["f5"].get(p, [])]
        xs10 = [v for r in records for v in r["f10"].get(p, [])]
        if not xs5:
            continue
        t, pv = paired_t(xs5)
        out[p] = {
            "samples": len(xs5),
            "avg_5d": round(statistics.mean(xs5), 2),
            "win_5d": round(sum(1 for v in xs5 if v > 0) / len(xs5) * 100, 1),
            "avg_10d": round(statistics.mean(xs10), 2) if xs10 else None,
            "win_10d": round(sum(1 for v in xs10 if v > 0) / len(xs10) * 100, 1) if xs10 else None,
            "p_value": pv,
        }
    return out


def _verdict(stats, compare):
    """基于显著性给出克制、可解释的结论（不构成投资建议）。"""
    parts = []
    for key, label in (("original", "做T规则引擎"), ("xuxiang", "徐翔八诀")):
        s = stats[key]
        if s["n"] < 10:
            parts.append("%s样本不足10只，暂不做统计判断" % label)
        elif s["p_value"] is not None and s["p_value"] < 0.05 and s["avg_excess"] > 0:
            parts.append("%s超额收益为正且显著（p=%.3f）——样本内有跑赢基准的证据" % (label, s["p_value"]))
        elif s["p_value"] is not None and s["p_value"] < 0.05 and s["avg_excess"] < 0:
            parts.append("%s显著跑输基准（p=%.3f）——需警惕" % (label, s["p_value"]))
        else:
            parts.append("%s超额收益均值%+.1f%%但未达显著（p=%s）——尚不能排除运气成分" % (
                label, s["avg_excess"], s["p_value"]))
    if compare["p_value"] is not None and compare["p_value"] < 0.05:
        winner = "做T规则引擎" if compare["avg_diff"] > 0 else "徐翔八诀"
        parts.append("两套策略差异显著，%s更优" % winner)
    else:
        parts.append("两套策略差异不显著，样本不足以判定孰优")
    parts.append("单期样本 + 同一市场环境下统计，不等于未来有效性；不构成投资建议。")
    return "；".join(parts)


def summarize(records, failed):
    if not records:
        return {"error": "没有有效回测样本"}
    stats = {
        "original": _strategy_stats(records, "original"),
        "xuxiang": _strategy_stats(records, "xuxiang"),
    }
    diffs = [r["original"]["excess_return"] - r["xuxiang"]["excess_return"] for r in records]
    t, p = paired_t(diffs)
    a_win = sum(1 for v in diffs if v > 0)
    b_win = sum(1 for v in diffs if v < 0)
    compare = {
        "a_wins": a_win, "b_wins": b_win, "ties": len(diffs) - a_win - b_win,
        "a_win_rate": round(a_win / len(diffs) * 100, 1),
        "avg_diff": round(statistics.mean(diffs), 2),
        "t_stat": t, "p_value": p,
    }
    phase_stats = _phase_stats(records)
    out = {
        "sample_count": len(records),
        "failed_count": len(failed),
        "failed": failed[:30],
        "stats": stats,
        "compare": compare,
        "phase_stats": phase_stats,
        "verdict": _verdict(stats, compare),
    }
    # 明细表（精简字段，前端可排序）
    out["records"] = [{
        "code": r["code"], "name": r["name"], "phase": r["phase"],
        "o_ret": r["original"]["total_return"], "o_exc": r["original"]["excess_return"],
        "o_trades": r["original"]["trade_count"], "o_mdd": r["original"]["max_drawdown"],
        "x_ret": r["xuxiang"]["total_return"], "x_exc": r["xuxiang"]["excess_return"],
        "x_trades": r["xuxiang"]["trade_count"], "x_mdd": r["xuxiang"]["max_drawdown"],
        "bh": r["original"]["buy_hold_return"], "signals": r["signals"],
    } for r in records]
    return out


# ---------- 主入口 ----------
def batch_run(codes, count=180, cash=1000000, cooldown=5, min_bars=30, workers=4):
    """codes: [(code, name), ...]。返回汇总 + 明细。"""
    t0 = time.time()
    if not codes:
        return {"error": "股票池为空"}

    tasks = [(c, n, count, cash, cooldown, min_bars) for c, n in codes]
    results = []
    if len(tasks) <= workers:
        results = [_one_args(t) for t in tasks]
    else:
        # 用线程池而非进程池：Windows 下进程池在 Flask 请求线程里启动子进程
        # 要重新导入整个应用，实测 16 只反而从 5 秒拖到 27 秒；线程池无此开销，
        # 取数部分仍能并发，计算部分受 GIL 限制但整体更快更稳。
        with ThreadPoolExecutor(max_workers=workers) as ex:
            results = list(ex.map(_one_args, tasks))

    records = [r for r in results if r]
    failed = [codes[i][0] for i, r in enumerate(results) if not r]
    out = summarize(records, failed)
    if "error" not in out:
        out.update({
            "params": {"count": count, "cash": cash, "cooldown": cooldown,
                       "requested": len(codes), "min_bars": min_bars},
            "elapsed": round(time.time() - t0, 2),
        })
    return out


def cached_batch_run(codes, count=180, cash=1000000, cooldown=5, workers=4):
    """按股票池+参数缓存，避免重复请求触发行情限频。"""
    key = json.dumps({"codes": [c for c, _ in codes], "count": count,
                      "cash": cash, "cooldown": cooldown}, sort_keys=True)
    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < _CACHE_TTL:
        out = dict(hit[1])
        out["cache_hit"] = True
        return out
    out = batch_run(codes, count, cash, cooldown, workers=workers)
    if "error" not in out:
        if len(_CACHE) >= _CACHE_MAX:
            _CACHE.pop(next(iter(_CACHE)))
        _CACHE[key] = (time.time(), out)
    return out


if __name__ == "__main__":
    from scanner import market_snapshot, prefilter
    snap = market_snapshot()
    pool = prefilter(snap, pool=32)
    codes = [(x["code"], x["name"]) for x in pool]
    r = batch_run(codes, count=180)
    if "error" in r:
        print(r["error"])
    else:
        print("样本 %d，失败 %d，耗时 %.1fs" % (
            r["sample_count"], r["failed_count"], r["elapsed"]))
        for k in ("original", "xuxiang"):
            s = r["stats"][k]
            print("%-8s 平均收益%+.1f%% 中位%+.1f%% 超额%+.1f%% 跑赢基准%.0f%% 显著p=%s" % (
                k, s["avg_return"], s["median_return"], s["avg_excess"],
                s["win_vs_bh"], s["p_value"]))
        print(r["verdict"])
        print("相位归因:", r["phase_stats"])
