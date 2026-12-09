# -*- coding: utf-8 -*-
"""做T交易指引应用 — Flask 后端。"""
import os
import sys
import traceback

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from flask import Flask, jsonify, render_template, request

from data_source import get_kline, get_daily, get_name
from peers import recommend
from signals import analyze, macd
from scanner import scan as scan_market
from backtest import run as run_backtest
from batch_backtest import cached_batch_run, resolve_codes
from guide import run_step as run_guide_step

app = Flask(__name__)


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/analyze", methods=["POST"])
def api_analyze():
    try:
        data = request.get_json(force=True) or {}
        code = str(data.get("code", "")).strip()
        period = data.get("period", "day")
        scale = int(data.get("scale", 5))
        count = min(int(data.get("count", 120)), 300)
        buy_date = data.get("buy_date", "")
        try:
            buy_price = float(data.get("buy_price", 0) or 0)
        except (TypeError, ValueError):
            buy_price = 0.0
        try:
            qty = int(data.get("qty", 0) or 0)
        except (TypeError, ValueError):
            qty = 0

        if not code:
            return jsonify({"error": "请输入股票代码"}), 400
        if period not in ("day", "min"):
            period = "day"

        name = get_name(code)
        rows = get_kline(code, period="day" if period == "day" else "min",
                         count=count, minute_scale=scale)
        if not rows:
            return jsonify({"error": "未能获取K线数据，请检查代码或稍后重试"}), 502

        result = analyze(rows)
        if "error" in result:
            return jsonify({"error": result["error"]}), 422

        peers = recommend(code, name)

        # 持仓盈亏
        holding = None
        if buy_price > 0:
            last = rows[-1]["close"]
            holding = {
                "buy_date": buy_date,
                "buy_price": round(buy_price, 3),
                "qty": qty,
                "last_price": round(last, 3),
                "pnl": round((last - buy_price) * qty, 2),
                "pnl_pct": round((last / buy_price - 1) * 100, 2) if buy_price else 0,
                "cost": round(buy_price * qty, 2),
            }

        # 同类标的K线（指数+ETF+最多4只同类个股），用于一屏对照
        comparison = []
        seen = set()
        candidates = [peers["index_code"], peers["etf_code"]] + [p["code"] for p in peers["peers"][:4]]
        # ETF 可能匹配不到，空代码直接跳过，避免无效请求
        for item in [c for c in candidates if c]:
            if item in seen:
                continue
            seen.add(item)
            crows = get_kline(item, period="day" if period == "day" else "min",
                              count=min(count, 120), minute_scale=scale)
            if crows:
                # 对照图只需 MACD 曲线，直接算指标即可；
                # 不要走 analyze()——数据不足30根时它返回 {"error":...}，取 ["macd"] 会 500
                comparison.append({
                    "code": item,
                    "name": get_name(item),
                    "role": "指数" if item == peers["index_code"] else ("ETF" if item == peers["etf_code"] else "同类"),
                    "rows": crows,
                    "macd": macd([r["close"] for r in crows]),
                })

        return jsonify({
            "code": code,
            "name": name,
            "period": period,
            "scale": scale if period == "min" else None,
            "rows": rows,
            "analysis": result,
            "peers": peers,
            "comparison": comparison,
            "holding": holding,
        })
    except Exception as e:
        traceback.print_exc()
        return jsonify({"error": "服务内部错误: %s" % e}), 500


@app.route("/api/scan", methods=["POST"])
def api_scan():
    """全市场八诀相位选股扫描。"""
    try:
        data = request.get_json(force=True) or {}
        pool = min(max(int(data.get("pool", 400)), 50), 1000)
        phase = str(data.get("phase", "all"))
        r = scan_market(pool=pool, phase_filter=phase)
        return jsonify(r)
    except Exception as e:
        traceback.print_exc()
        return jsonify({"error": "扫描失败: %s" % e}), 500


@app.route("/api/backtest", methods=["POST"])
def api_backtest():
    """双方法论量化回测。"""
    try:
        data = request.get_json(force=True) or {}
        code = str(data.get("code", "")).strip()
        if not code:
            return jsonify({"error": "请输入股票代码"}), 400
        count = min(max(int(data.get("count", 300)), 120), 800)
        try:
            cash = float(data.get("cash", 1000000) or 1000000)
        except (TypeError, ValueError):
            cash = 1000000.0
        cash = min(max(cash, 10000), 100000000)
        cooldown = min(max(int(data.get("cooldown", 5)), 0), 30)

        rows = get_daily(code, count)
        if not rows:
            return jsonify({"error": "未能获取K线数据"}), 502
        r = run_backtest(code, rows, init_cash=cash, cooldown=cooldown)
        if "error" in r:
            return jsonify({"error": r["error"]}), 422
        r["name"] = get_name(code)
        return jsonify(r)
    except Exception as e:
        traceback.print_exc()
        return jsonify({"error": "回测失败: %s" % e}), 500


@app.route("/api/batch_backtest", methods=["POST"])
def api_batch_backtest():
    """批量回测统计：股票池层面验证两套策略是否稳定有效。"""
    try:
        data = request.get_json(force=True) or {}
        codes, source = resolve_codes(data.get("codes", ""), data.get("pool", 0))
        if not codes:
            return jsonify({"error": "请提供股票代码，或选择全市场股票池"}), 400
        count = min(max(int(data.get("count", 180)), 120), 500)
        try:
            cash = float(data.get("cash", 1000000) or 1000000)
        except (TypeError, ValueError):
            cash = 1000000.0
        cash = min(max(cash, 10000), 100000000)
        cooldown = min(max(int(data.get("cooldown", 5)), 0), 30)

        r = cached_batch_run(codes, count=count, cash=cash, cooldown=cooldown)
        if "error" in r:
            return jsonify({"error": r["error"]}), 422
        r["source"] = source
        return jsonify(r)
    except Exception as e:
        traceback.print_exc()
        return jsonify({"error": "批量回测失败: %s" % e}), 500


@app.route("/api/guide", methods=["POST"])
def api_guide():
    """引导式做T：按步返回日线→60分→15分→5分→作战卡。"""
    try:
        data = request.get_json(force=True) or {}
        code = str(data.get("code", "")).strip()
        if not code:
            return jsonify({"error": "请输入股票代码"}), 400
        step = min(max(int(data.get("step", 1)), 1), 5)
        ctx = data.get("context") or {}
        if not isinstance(ctx, dict):
            ctx = {}
        r = run_guide_step(step, code, get_name(code), ctx)
        if "error" in r:
            return jsonify(r), 422
        return jsonify(r)
    except Exception as e:
        traceback.print_exc()
        return jsonify({"error": "引导分析失败: %s" % e}), 500


if __name__ == "__main__":
    print("做T交易指引应用启动: http://127.0.0.1:8899")
    app.run(host="127.0.0.1", port=8899, debug=False, threaded=True)
