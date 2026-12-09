# -*- coding: utf-8 -*-
"""徐翔八诀 —— 主力控盘周期量价规则引擎。

把「建仓→吸筹→洗盘→拉升→派发→出货」的八句操盘口诀转成可计算规则。

设计原则：
1. 每条规则独立输出 {triggered, signal, score, evidence, detail}，可追溯、可解释。
2. 评分符号遵循项目统一约定：正分=卖出方向、负分=买入方向、0=中性/持有。
3. 第8句「卖在人声鼎沸处」是舆情信号，纯K线无法获取，只能用
   「天量 + 价格高位分位 + 累计大涨」做代理，明确标注 proxy=True，绝不伪装成精确信号。
4. 本模块只做规则判断，不含预测；所有结论仅供参考，不构成投资建议。
"""


def _chg(rows, i):
    """第 i 根相对前一根的涨跌幅（%）。"""
    if i < 1 or rows[i - 1]["close"] <= 0:
        return 0.0
    return (rows[i]["close"] / rows[i - 1]["close"] - 1) * 100


def _vol_ma(rows, i, n=5):
    """第 i 根之前 n 根的平均成交量（不含当日，代表近期常态量）。"""
    seg = rows[max(0, i - n):i]
    if not seg:
        return rows[i]["volume"] if i < len(rows) else 0.0
    return sum(r["volume"] for r in seg) / len(seg)


def _pos_rank(closes):
    """现价在近区间中的分位 0~1。"""
    n = len(closes)
    if n < 2:
        return 0.5
    lo, hi = min(closes), max(closes)
    if hi <= lo:
        return 0.5
    return (closes[-1] - lo) / (hi - lo)


def _rule(rid, name, maxim, phase):
    return {
        "id": rid, "name": name, "maxim": maxim, "phase": phase,
        "triggered": False, "signal": "none", "score": 0,
        "evidence": "", "detail": {}, "proxy": False,
    }


def evaluate(rows):
    """输入K线数组，输出八诀研判结果。"""
    n = len(rows)
    out = {
        "available": n >= 30,
        "rules": [], "phase": "数据不足", "phase_desc": "",
        "net": 0, "triggered_count": 0, "summary": "",
    }
    if n < 30:
        out["summary"] = "K线不足30根，无法运行徐翔八诀"
        for i, nm, mx, ph in [
            (1, "不挖深坑不建仓", "主力先往下砸盘制造恐慌，真正的底是套牢者麻木时", "建仓"),
            (2, "买横买坑不买竖", "横盘磨叽和砸出坑的才是收筹码处，竖起来的大阳线是准备卖给你", "吸筹"),
            (3, "连续小涨要大涨", "股价不温不火但重心持续上移，别嫌慢", "拉升前"),
            (4, "急跌无量是洗盘", "价格砸下来但量没放，是主力在门口喊一嗓子吓你", "洗盘"),
            (5, "急跌放量马上撤", "量跟着价格一起冲，是真着火了，所有人都在往外挤", "风险"),
            (6, "快速冲高要回落", "开盘猛拉但封不住板，是拍卖会上的托在抬价", "诱多"),
            (7, "连续大涨要离场", "连拉大阳、研报开始推、人人都在聊时，主力在倒货", "派发"),
            (8, "卖在人声鼎沸处", "家族群转链接、饭桌谈涨停、不炒股的都来问开户", "情绪顶"),
        ]:
            out["rules"].append(_rule(i, nm, mx, ph))
        return out

    closes = [r["close"] for r in rows]
    last = closes[-1]
    rules = []

    # ---- 1. 不挖深坑不建仓 ----
    r = _rule(1, "不挖深坑不建仓",
              "主力先往下砸盘制造恐慌，真正的底是套牢者麻木、连骂街都没人骂的时候", "建仓")
    look = min(60, n)
    seg = rows[-look:]
    hi_off = max(range(look), key=lambda k: seg[k]["high"])
    after = seg[hi_off:]
    lo_off = min(range(len(after)), key=lambda k: after[k]["low"])
    lo_off += hi_off
    peak, bottom = seg[hi_off]["high"], seg[lo_off]["low"]
    drawdown = (peak - bottom) / peak * 100 if peak > 0 else 0
    near_bottom = bottom * 0.95 <= last <= bottom * 1.20
    post_lows = [seg[k]["low"] for k in range(lo_off + 1, look)]
    stable = not post_lows or min(post_lows) >= bottom * 0.97
    if drawdown >= 20 and near_bottom and stable:
        r["triggered"] = True
        r["signal"], r["score"] = "buy", -1
        r["evidence"] = "近%d日自高点回撤 %.1f%%，现价距坑底 +%.1f%% 且坑底企稳——主力挖坑区，可低吸建仓" % (
            look, drawdown, (last / bottom - 1) * 100)
        r["detail"] = {"peak": round(peak, 3), "bottom": round(bottom, 3),
                       "drawdown_pct": round(drawdown, 1), "peak_date": seg[hi_off]["date"],
                       "bottom_date": seg[lo_off]["date"]}
    rules.append(r)

    # ---- 2. 买横买坑不买竖 ----
    r = _rule(2, "买横买坑不买竖",
              "横盘磨叽的和砸出坑的票才是主力收筹码处，竖起来的大阳线反而是准备卖给你的", "吸筹")
    last10 = rows[-10:]
    lo10 = min(x["low"] for x in last10)
    hi10 = max(x["high"] for x in last10)
    rng10 = (hi10 - lo10) / lo10 * 100 if lo10 > 0 else 0
    horizontal = rng10 <= 6.0
    big_up = None
    for i in range(n - 2, n):
        ch = _chg(rows, i)
        body = (rows[i]["close"] - rows[i]["open"]) / rows[i]["open"] * 100 if rows[i]["open"] else 0
        if ch >= 5.0 and body >= 3.5:
            big_up = (rows[i]["date"], ch, body)
            break
    if big_up:
        r["triggered"] = True
        r["signal"], r["score"] = "sell", 1
        r["phase"] = "派发警惕"
        r["evidence"] = "近2根竖起大阳线（%s 涨 %.1f%%、实体 %.1f%%）——口诀『不买竖』，此处是主力派发，勿追高" % (
            big_up[0], big_up[1], big_up[2])
        r["detail"] = {"big_up_date": big_up[0], "big_up_pct": round(big_up[1], 1),
                       "range10_pct": round(rng10, 1)}
    elif horizontal:
        r["triggered"] = True
        r["signal"], r["score"] = "buy", -1
        r["evidence"] = "近10日振幅仅 %.1f%%（%.2f–%.2f），横盘磨叽——主力收筹码处，可低吸" % (
            rng10, lo10, hi10)
        r["detail"] = {"range10_pct": round(rng10, 1), "low": round(lo10, 3), "high": round(hi10, 3)}
    elif rules[0]["triggered"]:
        r["triggered"] = True
        r["signal"], r["score"] = "buy", -1
        r["evidence"] = "处于深坑区（见第1诀），口诀『买坑』——主力借恐慌收集筹码"
        r["detail"] = {"from_rule": 1}
    rules.append(r)

    # ---- 3. 连续小涨要大涨 ----
    r = _rule(3, "连续小涨要大涨",
              "股价不温不火但重心持续上移，别嫌慢，很多人就是在这阶段没耐心交出筹码", "拉升前")
    if n >= 7:
        ch6 = [_chg(rows, i) for i in range(n - 6, n)]
        small_up = [c for c in ch6 if 0 < c <= 3.2]
        cum = (closes[-1] / closes[-7] - 1) * 100
        if len(small_up) >= 5 and max(ch6) <= 4.2 and cum >= 3.0:
            r["triggered"] = True
            r["signal"], r["score"] = "buy", -1
            r["evidence"] = "近6日 %d 根小阳、最大单日 %.1f%%，累计上移 %.1f%%——重心缓抬，持股待涨" % (
                len(small_up), max(ch6), cum)
            r["detail"] = {"days": 6, "up_days": len(small_up),
                           "max_chg_pct": round(max(ch6), 1), "cum_pct": round(cum, 1)}
    rules.append(r)

    # ---- 4. 急跌无量是洗盘 ----
    r4 = _rule(4, "急跌无量是洗盘",
               "价格砸下来但成交量没怎么放，说明没人真跑，是主力在门口喊了一嗓子吓你出去", "洗盘")
    # ---- 5. 急跌放量马上撤 ----
    r5 = _rule(5, "急跌放量马上撤",
               "量跟着价格一起冲，那是真着火了，所有人都在往外挤，你得先跑", "风险")
    for i in range(n - 1, max(0, n - 4), -1):
        ch = _chg(rows, i)
        if ch <= -3.0:
            base_vol = _vol_ma(rows, i, 5)
            ratio = rows[i]["volume"] / base_vol if base_vol > 0 else 1.0
            if ratio <= 0.85:
                r4["triggered"] = True
                r4["signal"], r4["score"] = "hold", 0
                r4["evidence"] = "%s 急跌 %.1f%%，量能仅为前5日均量的 %.2f 倍——无量下跌是洗盘，持仓不恐慌" % (
                    rows[i]["date"], ch, ratio)
                r4["detail"] = {"date": rows[i]["date"], "chg_pct": round(ch, 1), "vol_ratio": round(ratio, 2)}
            elif ratio >= 1.5:
                r5["triggered"] = True
                r5["signal"], r5["score"] = "sell", 2
                r5["evidence"] = "%s 急跌 %.1f%%，量能达前5日均量的 %.2f 倍——放量下杀是真跌，先撤" % (
                    rows[i]["date"], ch, ratio)
                r5["detail"] = {"date": rows[i]["date"], "chg_pct": round(ch, 1), "vol_ratio": round(ratio, 2)}
            # 0.85~1.5 倍属常态量，急跌但量能无异常，两条都不触发
            break
    rules.extend([r4, r5])

    # ---- 6. 快速冲高要回落 ----
    r = _rule(6, "快速冲高要回落",
              "开盘半小时猛拉七八个点但封不住板，等于拍卖会上的托在抬价，别追，等回落站稳再说", "诱多")
    i = n - 1
    prev = closes[i - 1]
    if prev > 0:
        intraday = (rows[i]["high"] / prev - 1) * 100
        upper = (rows[i]["high"] - max(rows[i]["open"], rows[i]["close"])) / prev * 100
        close_ch = _chg(rows, i)
        if intraday >= 5.0 and upper >= 2.5 and close_ch < intraday * 0.6:
            r["triggered"] = True
            r["signal"], r["score"] = "sell", 1
            r["phase"] = "诱多"
            r["evidence"] = "%s 盘中冲高 %.1f%% 但收涨仅 %.1f%%，上影 %.1f%%——封不住板是托在抬价，勿追" % (
                rows[i]["date"], intraday, close_ch, upper)
            r["detail"] = {"date": rows[i]["date"], "intraday_pct": round(intraday, 1),
                           "close_chg_pct": round(close_ch, 1), "upper_shadow_pct": round(upper, 1)}
    rules.append(r)

    # ---- 7. 连续大涨要离场 ----
    r = _rule(7, "连续大涨要离场",
              "连拉大阳线、研报开始推、人人都在聊时，主力在一点点往外倒货，吃到六七成就该下桌", "派发")
    if n >= 6:
        cum5 = (closes[-1] / closes[-6] - 1) * 100
        big_days = sum(1 for i in range(n - 5, n) if _chg(rows, i) >= 3.0)
        big_dates = [rows[i]["date"] for i in range(n - 5, n) if _chg(rows, i) >= 3.0]
        if cum5 >= 15.0 and big_days >= 3:
            r["triggered"] = True
            r["signal"], r["score"] = "sell", 2
            r["evidence"] = "近5日累计涨 %.1f%%，其中 %d 根涨幅≥3%%的大阳——拉高派发区，吃到六七成就下桌" % (
                cum5, big_days)
            r["detail"] = {"cum5_pct": round(cum5, 1), "big_days": big_days, "big_dates": big_dates}
    rules.append(r)

    # ---- 8. 卖在人声鼎沸处（代理信号） ----
    r = _rule(8, "卖在人声鼎沸处",
              "家族群开始转股票链接、饭桌不谈孩子谈涨停、不炒股的人都来问怎么开户，就是该走的时候", "情绪顶")
    r["proxy"] = True
    seg60 = rows[-min(60, n):]
    max_vol = max(x["volume"] for x in seg60)
    today_vol = rows[-1]["volume"]
    rank = _pos_rank([x["close"] for x in seg60])
    cum20 = (closes[-1] / closes[-21] - 1) * 100 if n >= 21 else 0.0
    if today_vol >= max_vol * 0.98 and rank >= 0.85 and cum20 >= 20.0:
        r["triggered"] = True
        r["signal"], r["score"] = "sell", 2
        r["evidence"] = "创近60日天量（%.0f）、价格处 %.0f%% 高位、20日累涨 %.1f%%——情绪顶代理信号，警惕见顶" % (
            today_vol, rank * 100, cum20)
        r["detail"] = {"today_vol": round(today_vol), "max_vol60": round(max_vol),
                       "pos_rank": round(rank, 2), "cum20_pct": round(cum20, 1)}
    rules.append(r)

    # ---- 相位研判（风控优先：出货 > 派发 > 风险 > 洗盘 > 拉升 > 吸筹） ----
    phase_order = ["情绪顶", "派发", "派发警惕", "诱多", "风险", "洗盘", "拉升前", "吸筹", "建仓"]
    phase_map = {
        "情绪顶": "人声鼎沸，情绪见顶——该走的时候",
        "派发": "连拉大阳、放量滞涨——主力倒货中",
        "派发警惕": "竖起大阳引诱追高——派发警惕",
        "诱多": "冲高回落、封板不实——托在抬价",
        "风险": "放量下杀，真跌而非洗盘——先撤",
        "洗盘": "无量急跌，主力吓筹——持仓不慌",
        "拉升前": "小涨缓抬重心——主力吸筹待拉升",
        "吸筹": "横盘磨叽收筹码——吸筹区",
        "建仓": "深坑恐慌见底——主力建仓区",
    }
    fired = [x for x in rules if x["triggered"]]
    phase = "无明确相位"
    phase_desc = "八诀均未触发，维持原趋势判断，按既有纪律操作"
    for p in phase_order:
        if any(x["phase"] == p for x in fired):
            phase = p
            phase_desc = phase_map[p]
            break

    raw = sum(x["score"] for x in fired)
    net = max(-2, min(2, raw))  # 有限权重并入主评分
    if net >= 1:
        summary = "徐翔八诀触发 %d 条，相位【%s】，风控偏卖出（净分 +%d）" % (len(fired), phase, net)
    elif net <= -1:
        summary = "徐翔八诀触发 %d 条，相位【%s】，偏买入低吸（净分 %d）" % (len(fired), phase, net)
    else:
        summary = "徐翔八诀触发 %d 条，相位【%s】，中性/持有（净分 0）" % (len(fired), phase)

    return {
        "available": True,
        "rules": rules,
        "phase": phase,
        "phase_desc": phase_desc,
        "net": net,
        "triggered_count": len(fired),
        "summary": summary,
    }


if __name__ == "__main__":
    # 自测：横盘 + 小涨场景
    rows = [{"date": "d%d" % i, "open": 10, "close": 10 + i * 0.03,
             "high": 10 + i * 0.03 + 0.1, "low": 10 + i * 0.03 - 0.1,
             "volume": 1000} for i in range(60)]
    r = evaluate(rows)
    print(r["summary"])
    for x in r["rules"]:
        if x["triggered"]:
            print("  [%d] %s: %s" % (x["id"], x["name"], x["evidence"]))
