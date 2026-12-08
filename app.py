# -*- coding: utf-8 -*-
"""做T交易指引应用 — Flask 后端。"""
import os
import sys
import traceback

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from flask import Flask, jsonify, render_template, request

from data_source import get_kline, get_name
from peers import recommend
from signals import analyze, macd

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


if __name__ == "__main__":
    print("做T交易指引应用启动: http://127.0.0.1:8899")
    app.run(host="127.0.0.1", port=8899, debug=False, threaded=True)
