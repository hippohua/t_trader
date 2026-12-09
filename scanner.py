# -*- coding: utf-8 -*-
"""全市场八诀相位选股扫描器。

三级漏斗：
1. 东财 clist 拉全市场A股快照（毫秒级，含涨跌幅/量比/换手/成交额/市值）
2. 过滤 ST / 停牌 / 市值过小 / 成交额过低，按成交额排序取活跃股池
3. 并发拉日K线，逐只跑八诀，按相位/净分筛选与排序

只做规则筛选，不预测涨跌；结果仅供参考，不构成投资建议。
"""
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from data_source import get_daily_sina, get_daily_eastmoney
from xuxiang import evaluate as xx_evaluate

SESSION = requests.Session()
SESSION.trust_env = False
HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"}

# K线缓存：同一批扫描短时间内重复请求直接复用，避免高频触发接口限频
_KLINE_CACHE = {}
_KLINE_TTL = 600  # 10分钟

# 沪深A股（含主板/创业板/科创板），排除B股
FS_ALL = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23"
SNAP_FIELDS = "f12,f14,f2,f3,f5,f6,f8,f10,f20"

# 相位分组，供前端筛选
BUY_PHASES = ("建仓", "吸筹", "拉升前", "洗盘")
RISK_PHASES = ("情绪顶", "派发", "派发警惕", "风险", "诱多")


def _num(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _snapshot_page(pn, retries=4):
    """拉一页快照（东财 clist 每页硬上限 100 条），失败退避重试。"""
    import time as _time
    for attempt in range(retries):
        try:
            r = SESSION.get(
                "https://push2.eastmoney.com/api/qt/clist/get",
                params={"pn": pn, "pz": 100, "po": 1, "np": 1, "fltt": 2,
                        "invt": 2, "fid": "f6", "fs": FS_ALL, "fields": SNAP_FIELDS,
                        "_": int(_time.time() * 1000)},
                headers=HEADERS, timeout=20,
            )
            data = r.json().get("data") or {}
            diff = data.get("diff") or []
            if diff:
                return data.get("total", 0), diff
        except Exception:
            pass
        _time.sleep(0.5 * (attempt + 1))
    return 0, []


_SNAP_CACHE = {}
_SNAP_TTL = 300  # 5分钟


def market_snapshot():
    """全市场A股快照列表（并发分页拉取，5分钟缓存）。"""
    import time as _time
    hit = _SNAP_CACHE.get("all")
    if hit and _time.time() - hit[0] < _SNAP_TTL and hit[1]:
        return hit[1]
    total, first = _snapshot_page(1)
    if not first:
        return hit[1] if hit else []
    pages = (total + 99) // 100
    out = [_parse_snap(d) for d in first]
    if pages > 1:
        with ThreadPoolExecutor(max_workers=4) as ex:
            futs = {ex.submit(_snapshot_page, pn): pn for pn in range(2, pages + 1)}
            for fut in as_completed(futs):
                _, diff = fut.result()
                out.extend(_parse_snap(d) for d in diff)
    if len(out) >= total * 0.8:  # 拿到80%以上才缓存，避免限频时缓存残缺结果
        _SNAP_CACHE["all"] = (_time.time(), out)
    return out


def _parse_snap(d):
    code, name = str(d.get("f12", "")), str(d.get("f14", ""))
    return {
        "code": code, "name": name,
        "price": _num(d.get("f2")), "chg": _num(d.get("f3")),
        "volume": _num(d.get("f5")), "amount": _num(d.get("f6")),
        "turnover": _num(d.get("f8")), "vol_ratio": _num(d.get("f10")),
        "mktcap": _num(d.get("f20")),
    }


def prefilter(snapshot, pool=400, min_amount=5e7, min_mktcap=2e9):
    """快照粗筛：排除ST/退市/停牌/微盘，按成交额取活跃股池。"""
    out = []
    for x in snapshot:
        nm = x["name"].upper().replace(" ", "")
        if "ST" in nm or "退" in nm or "N" == nm[:1]:
            continue
        if x["price"] <= 0 or x["amount"] < min_amount or x["mktcap"] < min_mktcap:
            continue
        out.append(x)
    out.sort(key=lambda x: x["amount"], reverse=True)
    return out[:pool]


def _cached_kline(code, count):
    import time as _time
    key = (code, count)
    hit = _KLINE_CACHE.get(key)
    if hit and _time.time() - hit[0] < _KLINE_TTL and hit[1]:
        return hit[1]
    # 新浪对并发更友好，扫描首选新浪；失败再切东财
    rows = get_daily_sina(code, count)
    if not rows:
        rows = get_daily_eastmoney(code, count, retries=2)
    if rows:
        _KLINE_CACHE[key] = (_time.time(), rows)
    return rows


def _check_one(item, count=120):
    """对单只票拉K线跑八诀，返回候选结果或 None。"""
    try:
        # 扫描并发高，用新浪K线（对并发友好），失败切东财
        rows = _cached_kline(item["code"], count)
        if not rows or len(rows) < 30:
            return None
        xx = xx_evaluate(rows)
        if not xx["available"] or xx["triggered_count"] == 0:
            return None
        fired = [r for r in xx["rules"] if r["triggered"]]
        last = rows[-1]
        return {
            "code": item["code"], "name": item["name"],
            "price": round(last["close"], 3),
            "chg": round(item["chg"], 2),
            "amount": round(item["amount"] / 1e8, 2),  # 亿
            "turnover": round(item["turnover"], 2),
            "vol_ratio": round(item["vol_ratio"], 2),
            "mktcap": round(item["mktcap"] / 1e8, 1),
            "phase": xx["phase"],
            "phase_desc": xx["phase_desc"],
            "net": xx["net"],
            "triggered_count": xx["triggered_count"],
            "rules": [{"id": r["id"], "name": r["name"], "signal": r["signal"],
                       "score": r["score"], "evidence": r["evidence"]} for r in fired],
        }
    except Exception:
        return None


def scan(pool=400, phase_filter="all", max_workers=10, count=120):
    """执行扫描。phase_filter: all/buy/risk/建仓/吸筹/... 具体相位名。"""
    t0 = time.time()
    snap = market_snapshot()
    candidates = prefilter(snap, pool=pool)
    results = []
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futures = {ex.submit(_check_one, x, count): x for x in candidates}
        for fut in as_completed(futures):
            r = fut.result()
            if r:
                results.append(r)

    # 相位筛选
    if phase_filter == "buy":
        results = [x for x in results if x["phase"] in BUY_PHASES]
    elif phase_filter == "risk":
        results = [x for x in results if x["phase"] in RISK_PHASES]
    elif phase_filter and phase_filter != "all":
        results = [x for x in results if x["phase"] == phase_filter]

    # 排序：风控优先在前，再按触发条数、成交额
    order = {p: i for i, p in enumerate(
        ["情绪顶", "派发", "风险", "派发警惕", "诱多", "洗盘", "拉升前", "吸筹", "建仓"])}
    results.sort(key=lambda x: (order.get(x["phase"], 99), -x["triggered_count"], -x["amount"]))

    return {
        "total_market": len(snap),
        "pool_size": len(candidates),
        "matched": len(results),
        "elapsed": round(time.time() - t0, 2),
        "phase_filter": phase_filter,
        "results": results[:80],  # 最多返回80条，避免响应过大
    }


if __name__ == "__main__":
    import json
    r = scan(pool=200)
    print("全市场%d只 → 股池%d只 → 命中%d只, 耗时%.2fs" % (
        r["total_market"], r["pool_size"], r["matched"], r["elapsed"]))
    for x in r["results"][:10]:
        print("  %-8s %-6s 相位=%-6s 净分=%+d 触发%d条 %s" % (
            x["code"], x["name"], x["phase"], x["net"], x["triggered_count"],
            [z["id"] for z in x["rules"]]))
