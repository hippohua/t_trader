# -*- coding: utf-8 -*-
"""双方法论量化回测引擎。

对比两套策略在同只股票同一区间上的表现：
  A. 原做T规则引擎：analyze() 的综合评分（九转+尖尖+衰竭+趋势+MACD+八诀净分）
  B. 徐翔八诀：只看控盘周期相位与净分

严格的无前视偏差设计：
  - 第 i 根K线收盘后才计算信号（输入 rows[:i+1]，绝不含未来数据）
  - 信号在第 i+1 根开盘价成交
  - 手续费/印花税计入，避免"纸面收益"虚高

指标：总收益率、年化、最大回撤、胜率、交易次数、盈亏比、买入持有基准。
本回测为日线级别波段模拟，非日内做T；结果仅供参考，不构成投资建议。
"""
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from signals import analyze

BUY_PHASES = ("建仓", "吸筹", "拉升前", "洗盘")
RISK_PHASES = ("情绪顶", "派发", "派发警惕", "风险", "诱多")

COMMISSION = 0.0003   # 佣金万三（双向）
STAMP_TAX = 0.001     # 印花税千一（仅卖出）
MIN_LOT = 100         # 最小交易单位（股）


def _signal_original(day):
    """策略A：原做T规则引擎。返回 1=买入信号, -1=卖出信号, 0=无。"""
    score = day["advice"]["score"]
    if score <= -3:
        return 1
    if score >= 3:
        return -1
    return 0


def _signal_xuxiang(day):
    """策略B：徐翔八诀。返回 1=买入, -1=卖出, 0=无。"""
    xx = day["xuxiang"]
    if not xx["available"]:
        return 0
    strong_sell = any(r["triggered"] and abs(r["score"]) >= 2 for r in xx["rules"])
    if xx["phase"] in RISK_PHASES and strong_sell:
        return -1
    if xx["phase"] in ("建仓", "吸筹", "拉升前") and xx["net"] <= -1:
        return 1
    return 0


def _run_strategy(dates, opens, closes, daily, signal_fn, init_cash, cooldown, label, detail=True):
    """通用交易模拟：信号在第i根收盘产生，第i+1根开盘成交。"""
    cash = init_cash
    shares = 0
    entry_price = 0.0
    last_trade_idx = -999
    trades = []
    equity = []
    n = len(dates)

    for i in range(n):
        # ---- 成交：用第 i 根开盘价执行上一根产生的信号 ----
        if i > 0 and i - last_trade_idx >= cooldown:
            sig = signal_fn(daily[i - 1]) if daily[i - 1] else 0
            px = opens[i]
            if sig == 1 and cash > 0 and shares == 0:
                lots = int(cash / (px * MIN_LOT * (1 + COMMISSION)))
                if lots > 0:
                    qty = lots * MIN_LOT
                    cost = qty * px * (1 + COMMISSION)
                    cash -= cost
                    shares = qty
                    entry_price = px
                    last_trade_idx = i
                    trades.append({"date": dates[i], "side": "买入", "price": round(px, 3),
                                   "qty": qty, "amount": round(cost, 2), "reason": label + "买入信号"})
            elif sig == -1 and shares > 0:
                proceeds = shares * px * (1 - COMMISSION - STAMP_TAX)
                pnl = (px - entry_price) * shares - shares * px * (COMMISSION + STAMP_TAX) - entry_price * shares * COMMISSION
                cash += proceeds
                trades.append({"date": dates[i], "side": "卖出", "price": round(px, 3),
                               "qty": shares, "amount": round(proceeds, 2),
                               "pnl": round(pnl, 2),
                               "pnl_pct": round((px / entry_price - 1) * 100, 2),
                               "reason": label + "卖出信号"})
                shares = 0
                entry_price = 0.0
                last_trade_idx = i

        eq = cash + shares * closes[i]
        equity.append(round(eq, 2))

    # 期末强制平仓（按最后一根收盘价）
    if shares > 0:
        px = closes[-1]
        proceeds = shares * px * (1 - COMMISSION - STAMP_TAX)
        pnl = (px - entry_price) * shares - shares * px * (COMMISSION + STAMP_TAX) - entry_price * shares * COMMISSION
        cash += proceeds
        trades.append({"date": dates[-1], "side": "卖出", "price": round(px, 3),
                       "qty": shares, "amount": round(proceeds, 2), "pnl": round(pnl, 2),
                       "pnl_pct": round((px / entry_price - 1) * 100, 2), "reason": "回测结束平仓"})
        equity[-1] = round(cash, 2)

    return _metrics(equity, trades, dates, init_cash, closes, label, detail)


def _metrics(equity, trades, dates, init_cash, closes, label, detail=True):
    """计算绩效指标。detail=False 时去掉净值曲线与交易明细（批量统计用）。"""
    final = equity[-1]
    ret = (final / init_cash - 1) * 100

    # 最大回撤
    peak = equity[0]
    mdd = 0.0
    for v in equity:
        peak = max(peak, v)
        if peak > 0:
            mdd = max(mdd, (peak - v) / peak * 100)

    # 年化（按交易日252计）
    years = max(len(equity) / 252.0, 1 / 252.0)
    annual = ((final / init_cash) ** (1 / years) - 1) * 100 if final > 0 else -100

    # 胜率/盈亏比（按卖出成交统计）
    sells = [t for t in trades if t["side"] == "卖出" and "pnl" in t]
    wins = [t for t in sells if t["pnl"] > 0]
    losses = [t for t in sells if t["pnl"] <= 0]
    win_rate = len(wins) / len(sells) * 100 if sells else 0
    avg_win = sum(t["pnl"] for t in wins) / len(wins) if wins else 0
    avg_loss = abs(sum(t["pnl"] for t in losses) / len(losses)) if losses else 0
    pl_ratio = avg_win / avg_loss if avg_loss > 0 else 0

    # 买入持有基准
    bh_equity = [round(init_cash * closes[i] / closes[0], 2) for i in range(len(closes))]
    bh_ret = (bh_equity[-1] / init_cash - 1) * 100

    out = {
        "label": label,
        "final_equity": round(final, 2),
        "total_return": round(ret, 2),
        "annual_return": round(annual, 2),
        "max_drawdown": round(mdd, 2),
        "trade_count": len(sells),
        "win_rate": round(win_rate, 1),
        "avg_win": round(avg_win, 2),
        "avg_loss": round(avg_loss, 2),
        "pl_ratio": round(pl_ratio, 2),
        "buy_hold_return": round(bh_ret, 2),
        "excess_return": round(ret - bh_ret, 2),
    }
    if detail:
        out.update({"equity_curve": equity, "bh_curve": bh_equity, "trades": trades})
    return out


def run(code, rows, init_cash=1000000, cooldown=5, min_bars=30, detail=True):
    """主入口：对给定K线跑双策略回测。

    rows: 完整K线数组（建议≥120根，越多越有统计意义）
    detail=False: 批量统计用——不返回净值曲线与交易明细，额外输出逐日相位序列
                  供相位归因分析；单次请求响应体积大幅缩小。
    """
    if not rows or len(rows) < min_bars + 5:
        return {"error": "K线数量不足，至少需要 %d 根" % (min_bars + 5)}

    dates = [r["date"] for r in rows]
    opens = [r["open"] for r in rows]
    closes = [r["close"] for r in rows]

    # 逐日滚动计算信号（严格无前视：第 i 根只用 rows[:i+1]）
    daily = [None] * min_bars
    phase_seq = [None] * min_bars
    signals_log = []
    for i in range(min_bars, len(rows)):
        try:
            day = analyze(rows[:i + 1])
            if "error" in day:
                day = None
        except Exception:
            day = None
        daily.append(day)
        phase_seq.append(day["xuxiang"]["phase"] if day else None)
        if day:
            sa, sx = _signal_original(day), _signal_xuxiang(day)
            if sa or sx:
                signals_log.append({"date": dates[i], "close": round(closes[i], 3),
                                    "original": sa, "xuxiang": sx,
                                    "score": day["advice"]["score"],
                                    "phase": day["xuxiang"]["phase"]})

    a = _run_strategy(dates, opens, closes, daily, _signal_original,
                      init_cash, cooldown, "做T规则引擎", detail)
    b = _run_strategy(dates, opens, closes, daily, _signal_xuxiang,
                      init_cash, cooldown, "徐翔八诀", detail)

    # 本金不足一手的提示（避免静默零交易让用户误以为策略无效）
    warn = ""
    min_lot_cost = closes[-1] * MIN_LOT
    if init_cash < min_lot_cost:
        warn = "初始资金 %.0f 元不足买入一手（约 %.0f 元），无法成交。请提高本金。" % (init_cash, min_lot_cost)
    elif a["trade_count"] == 0 and b["trade_count"] == 0:
        warn = "两套策略均未产生成交，可尝试延长回测区间或调整冷却天数。"

    out = {
        "code": code,
        "bars": len(rows),
        "start": dates[0],
        "end": dates[-1],
        "init_cash": init_cash,
        "cooldown": cooldown,
        "dates": dates,
        "strategy_original": a,
        "strategy_xuxiang": b,
        "signals": signals_log[:200],
        "warning": warn,
        "note": "日线级别波段模拟，非日内做T。信号T日收盘生成、T+1开盘成交，已计佣金万三与印花税千一。",
    }
    if not detail:
        out["phase_seq"] = phase_seq  # 相位归因用；单次回测不输出以免响应过大
    return out


if __name__ == "__main__":
    from data_source import get_daily
    rows = get_daily("600519", 300)
    r = run("600519", rows)
    for key in ("strategy_original", "strategy_xuxiang"):
        s = r[key]
        print("%-10s 收益%+.1f%% 年化%+.1f%% 回撤%.1f%% 交易%d次 胜率%.0f%% 基准%+.1f%% 超额%+.1f%%" % (
            s["label"], s["total_return"], s["annual_return"], s["max_drawdown"],
            s["trade_count"], s["win_rate"], s["buy_hold_return"], s["excess_return"]))
    print("区间:", r["start"], "~", r["end"], "| 信号数:", len(r["signals"]))
