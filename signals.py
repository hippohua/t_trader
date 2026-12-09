# -*- coding: utf-8 -*-
"""做T信号检测引擎 — 把「同类相提、衰竭为佳、多点共振」转成可计算规则。

核心信号：
1. MACD(12,26,9) 及柱状面积
2. 神奇九转（TD Sequential）买卖结构
3. 尖尖（局部极值）与哆嗦（窄幅震荡簇）
4. 趋势判断：上行 / 下行 / 震荡（依据可追溯）
5. 衰竭：价格新高/新低但 MACD 柱面积或量能不跟随
6. 多点共振：多信号同向打分
7. 同类相提：尖尖找尖尖、单边找单边 → 给出买卖点与操作纪律
"""


# ---------- 基础指标 ----------
def ema(values, span):
    if not values:
        return []
    alpha = 2.0 / (span + 1)
    out = [float(values[0])]
    for v in values[1:]:
        out.append(float(v) * alpha + out[-1] * (1 - alpha))
    return out


def sma(values, span):
    out = []
    for i in range(len(values)):
        if i + 1 < span:
            out.append(None)
        else:
            out.append(sum(values[i + 1 - span:i + 1]) / span)
    return out


def macd(closes, fast=12, slow=26, signal=9):
    if len(closes) < slow + signal:
        n = len(closes)
        return {"dif": [0.0] * n, "dea": [0.0] * n, "hist": [0.0] * n}
    ef, es = ema(closes, fast), ema(closes, slow)
    dif = [a - b for a, b in zip(ef, es)]
    dea = ema(dif, signal)
    hist = [2 * (a - b) for a, b in zip(dif, dea)]
    return {"dif": dif, "dea": dea, "hist": hist}


# ---------- 1. 神奇九转 ----------
def _nine_seq(rows):
    """逐日九转计数序列，与 rows 等长。每根K线为 None 或 {num:1-9, type:'sell'/'buy'}。
    收盘价连续9天高于/低于各自4天前即为一个结构，满9后归零重计。
    前端据此把 1~9 每个数字都标在K线上（同花顺风格）。"""
    closes = [r["close"] for r in rows]
    n = len(closes)
    seq = [None] * n
    if n < 5:
        return seq
    up = down = 0
    for i in range(4, n):
        if closes[i] > closes[i - 4]:
            up += 1
            down = 0
        elif closes[i] < closes[i - 4]:
            down += 1
            up = 0
        else:
            up = down = 0
        if up:
            seq[i] = {"num": min(up, 9), "type": "sell"}
        elif down:
            seq[i] = {"num": min(down, 9), "type": "buy"}
        if up == 9:
            up = 0
        if down == 9:
            down = 0
    return seq


def nine_turns(rows):
    """返回最近完成的九转结构列表：{type:'buy9'/'sell9', index, date, price}"""
    seq = _nine_seq(rows)
    closes = [r["close"] for r in rows]
    signals = []
    for i, s in enumerate(seq):
        if s and s["num"] == 9:
            signals.append({
                "type": "sell9" if s["type"] == "sell" else "buy9",
                "index": i, "date": rows[i]["date"], "price": closes[i],
            })
    return signals[-8:]


# ---------- 2. 尖尖 / 哆嗦 ----------
def find_peaks(rows, window=3, min_gap=3):
    """尖尖：局部最高/最低点。返回 [{type:'top'/'bottom', index, date, price}]"""
    n = len(rows)
    out = []
    for i in range(window, n - window):
        highs = [rows[j]["high"] for j in range(i - window, i + window + 1)]
        lows = [rows[j]["low"] for j in range(i - window, i + window + 1)]
        if rows[i]["high"] == max(highs) and rows[i]["high"] > rows[i]["low"]:
            if not out or i - out[-1]["index"] >= min_gap:
                out.append({"type": "top", "index": i, "date": rows[i]["date"], "price": rows[i]["high"]})
        elif rows[i]["low"] == min(lows):
            if not out or i - out[-1]["index"] >= min_gap:
                out.append({"type": "bottom", "index": i, "date": rows[i]["date"], "price": rows[i]["low"]})
    return out[-12:]


def find_duosuo(rows, lookback=10, max_range=0.035):
    """哆嗦：窄幅震荡簇。返回最近一个 {start,end,low,high,date}"""
    if len(rows) < lookback + 2:
        return None
    seg = rows[-lookback:]
    hi = max(r["high"] for r in seg)
    lo = min(r["low"] for r in seg)
    if lo <= 0:
        return None
    rng = (hi - lo) / lo
    if rng <= max_range:
        return {
            "start": len(rows) - lookback,
            "end": len(rows) - 1,
            "high": hi,
            "low": lo,
            "date_start": seg[0]["date"],
            "date_end": seg[-1]["date"],
            "range_pct": round(rng * 100, 2),
        }
    return None


# ---------- 3. 趋势判断 ----------
def judge_trend(rows, md):
    """三重依据：均线排列 + 高低点结构 + MACD 位置。"""
    closes = [r["close"] for r in rows]
    n = len(closes)
    ma5 = sma(closes, 5)
    ma10 = sma(closes, 10)
    ma20 = sma(closes, 20)
    if n < 20:
        return {"trend": "数据不足", "score": 0, "reasons": ["K线数量不足20根"]}

    i = n - 1
    ma5v, ma10v, ma20v = ma5[i], ma10[i], ma20[i]
    score = 0
    reasons = []

    # 依据1：均线排列
    if ma5v and ma10v and ma20v:
        if ma5v > ma10v > ma20v:
            score += 2
            reasons.append("均线多头排列（MA5>MA10>MA20），上行结构")
        elif ma5v < ma10v < ma20v:
            score -= 2
            reasons.append("均线空头排列（MA5<MA10<MA20），下行结构")
        else:
            reasons.append("均线交织，方向未明")

    # 依据2：高低点结构（近5根 vs 前5根）
    recent = rows[-5:]
    prev = rows[-10:-5]
    rh = max(r["high"] for r in recent)
    rl = min(r["low"] for r in recent)
    ph = max(r["high"] for r in prev)
    pl = min(r["low"] for r in prev)
    if rh > ph and rl > pl:
        score += 2
        reasons.append("高点抬高、低点抬高，上行结构")
    elif rh < ph and rl < pl:
        score -= 2
        reasons.append("高点降低、低点降低，下行结构")
    else:
        reasons.append("高低点未形成单向推进，震荡结构")

    # 依据3：MACD 零轴与柱状方向
    dif, dea, hist = md["dif"], md["dea"], md["hist"]
    if dif[i] > 0 and dea[i] > 0:
        score += 1
        reasons.append("DIF/DEA 位于零轴上方，多头氛围")
    elif dif[i] < 0 and dea[i] < 0:
        score -= 1
        reasons.append("DIF/DEA 位于零轴下方，空头氛围")
    if hist[i] > hist[i - 1]:
        score += 1
        reasons.append("MACD 红柱放大/绿柱收敛，动能转强")
    elif hist[i] < hist[i - 1]:
        score -= 1
        reasons.append("MACD 柱体走弱，动能衰减")

    if score >= 3:
        trend = "上行"
    elif score <= -3:
        trend = "下行"
    else:
        trend = "震荡"

    return {
        "trend": trend,
        "score": score,
        "reasons": reasons,
        "ma5": round(ma5v, 3) if ma5v else None,
        "ma10": round(ma10v, 3) if ma10v else None,
        "ma20": round(ma20v, 3) if ma20v else None,
    }


# ---------- 4. 衰竭判断 ----------
def check_exhaustion(rows, md, peaks):
    """衰竭为佳：价格创新高/新低但 MACD 柱面积或量能不跟随。"""
    n = len(rows)
    if n < 30:
        return None
    hist = md["hist"]
    closes = [r["close"] for r in rows]
    vols = [r["volume"] for r in rows]
    i = n - 1

    # 找最近两个同类极值（尖尖）
    tops = [p for p in peaks if p["type"] == "top"][-2:]
    bottoms = [p for p in peaks if p["type"] == "bottom"][-2:]

    def area_around(idx, width=4):
        a = max(0, idx - width)
        b = min(n, idx + width + 1)
        return sum(max(0, hist[k]) for k in range(a, b)), sum(max(0, -hist[k]) for k in range(a, b))

    for pair, kind in ((tops, "top"), (bottoms, "bottom")):
        if len(pair) < 2:
            continue
        p1, p2 = pair
        if p2["index"] - p1["index"] < 4:
            continue
        a1, g1 = area_around(p1["index"])
        a2, g2 = area_around(p2["index"])
        v1 = sum(vols[max(0, p1["index"] - 2): min(n, p1["index"] + 3)])
        v2 = sum(vols[max(0, p2["index"] - 2): min(n, p2["index"] + 3)])
        if kind == "top" and p2["price"] >= p1["price"]:
            conditions = []
            if a2 < a1:
                conditions.append("MACD红柱面积缩小（%.2f→%.2f）" % (a1, a2))
            if v2 < v1:
                conditions.append("量能不持续（%.0f→%.0f）" % (v1, v2))
            if conditions:
                return {"type": "顶衰竭", "direction": "sell", "conditions": conditions,
                        "price": p2["price"], "date": p2["date"]}
        if kind == "bottom" and p2["price"] <= p1["price"]:
            conditions = []
            if g2 < g1:
                conditions.append("MACD绿柱面积缩小（%.2f→%.2f）" % (g1, g2))
            if v2 < v1:
                conditions.append("量能萎缩（%.0f→%.0f）" % (v1, v2))
            if conditions:
                return {"type": "底衰竭", "direction": "buy", "conditions": conditions,
                        "price": p2["price"], "date": p2["date"]}
    return None


# ---------- 5. 多点共振 + 买卖点 ----------
def build_advice(rows, md, trend, turns, peaks, duosuo, exhaustion, xx=None):
    """按方法论打分，输出买卖点、依据、操作纪律。

    xx: 徐翔八诀研判结果（可选），净分以有限权重并入，结论写入依据与纪律。
    """
    score = 0
    evidences = []
    n = len(rows)
    price = rows[-1]["close"]

    # 九转
    last9 = turns[-1] if turns else None
    if last9 and n - last9["index"] <= 5:
        if last9["type"] == "sell9":
            score += 2
            evidences.append("最近出现卖出九转（%s），短线见顶概率上升" % last9["date"])
        else:
            score -= 2
            evidences.append("最近出现买入九转（%s），短线见底概率上升" % last9["date"])

    # 尖尖（同类相提）
    peaks_recent = peaks[-3:]
    tops = [p for p in peaks_recent if p["type"] == "top"]
    bots = [p for p in peaks_recent if p["type"] == "bottom"]
    if tops and price >= tops[-1]["price"]:
        score += 1
        evidences.append("接近前尖尖高点 %.2f（同类相提：尖尖找尖尖，关注右侧卖出）" % tops[-1]["price"])
    if bots:
        score -= 1
        evidences.append("下方尖尖低点 %.2f 可作回接参考" % bots[-1]["price"])

    # 哆嗦
    if duosuo:
        evidences.append("处于哆嗦震荡区间 %.2f–%.2f（幅度%.1f%%），按震荡势高抛低吸"
                         % (duosuo["low"], duosuo["high"], duosuo["range_pct"]))

    # 衰竭
    if exhaustion:
        score += 2 if exhaustion["direction"] == "sell" else -2
        evidences.append("%s：%s" % (exhaustion["type"], "、".join(exhaustion["conditions"])))

    # 趋势：顺势而为——上行利于正T(低吸买入,记负分)，下行利于倒T(高抛卖出,记正分)
    # 注意：本项目统一约定「正分=卖出方向、负分=买入方向」，与趋势分的正负号相反
    score -= trend["score"]
    evidences.extend(trend["reasons"])

    # MACD 柱方向
    hist = md["hist"]
    if hist[-1] > 0 and hist[-1] < hist[-2]:
        score += 1
        evidences.append("MACD 红柱开始收敛，动能衰减，警惕冲高回落")
    if hist[-1] < 0 and hist[-1] > hist[-2]:
        score -= 1
        evidences.append("MACD 绿柱开始收敛，跌势趋缓")

    # 徐翔八诀：控盘周期研判，净分有限权重并入（±2封顶）
    if xx and xx.get("available"):
        score += xx["net"]
        if xx["net"] != 0:
            evidences.append("【徐翔八诀·%s】%s（%s）" % (
                xx["phase"], xx["phase_desc"], xx["summary"].split("，")[0]))
        # 只把最强的卖出/买入诀写入依据，避免刷屏
        fired = [x for x in xx["rules"] if x["triggered"] and x["score"] != 0]
        fired.sort(key=lambda x: abs(x["score"]), reverse=True)
        for x in fired[:2]:
            evidences.append("  └ 第%d诀「%s」：%s" % (x["id"], x["name"], x["evidence"]))

        # 风控否决：风控相位 + 存在强卖出诀(score≥2)时，即使净分被左侧买入诀抵消，
        # 也不得给出买入倾向。做T顺势低吸没错，但放量下杀/高位追买正是八诀要拦的陷阱。
        risk_phase = xx["phase"] in ("情绪顶", "派发", "派发警惕", "风险", "诱多")
        strong_sell = any(x["triggered"] and x["score"] >= 2 for x in xx["rules"])
        if risk_phase and strong_sell and score <= 0:
            score = 1
            evidences.append("【风控覆盖】八诀判定【%s】且有强卖出信号，否决买入倾向——先控风险" % xx["phase"])

    # 决策
    if score >= 3:
        action = "倒T卖出"
        strength = "强"
    elif score >= 1:
        action = "偏卖出 / 减仓"
        strength = "中"
    elif score <= -3:
        action = "正T买入"
        strength = "强"
    elif score <= -1:
        action = "偏买入 / 低吸"
        strength = "中"
    else:
        action = "持有观望"
        strength = "弱"

    discipline = [
        "进出金额要相等，不是股数；差价不够买回就先留着凑数",
        "有差价、够手续费就算成功，不贪",
        "手气不好不要乱动；每次成交都是独立事件",
        "朝上的尖尖，找朝下的尖尖卖；同类形态对应同类操作",
        "追涨必须设回撤止盈标准——没有标准就卖不出去",
    ]
    if trend["trend"] == "震荡":
        discipline.insert(0, "当前为震荡势：分时均线/程序笼子有效，追涨易左右打脸")
    elif trend["trend"] == "下行":
        discipline.insert(0, "当前为下行势：优先倒T先卖后买，别急着加仓")
    else:
        discipline.insert(0, "当前为上行势：可持有不动或做正T，回撤控利润")

    # 徐翔八诀的相位纪律（置于纪律首位，控盘周期优先于趋势）
    if xx and xx.get("available"):
        phase_rule = {
            "情绪顶": "人声鼎沸处该走就走，别赚最后一个铜板",
            "派发": "连续大涨已在派发，吃到六七成先下桌",
            "派发警惕": "竖起的大阳线不追，追涨必设回撤止盈",
            "诱多": "冲高封不住不追，等回落站稳再考虑",
            "风险": "放量下杀是真跌，先撤保本金再找机会",
            "洗盘": "无量急跌是洗盘，拿住筹码不被吓出去",
            "拉升前": "连续小涨别嫌慢，拿住等加速，别交出筹码",
            "吸筹": "横盘磨叽是收筹码处，可低吸但需耐心",
            "建仓": "深坑麻木处可低吸建仓，但需分批不重仓",
        }.get(xx["phase"])
        if phase_rule:
            discipline.insert(0, "【徐翔八诀·%s】%s" % (xx["phase"], phase_rule))

    return {
        "action": action,
        "strength": strength,
        "score": score,
        "price": round(price, 3),
        "evidences": evidences,
        "discipline": discipline,
        "last9": last9,
        "exhaustion": exhaustion,
        "peaks": peaks_recent,
        "duosuo": duosuo,
    }


def analyze(rows):
    """主入口：输入K线数组，输出全部分析结果。"""
    if not rows or len(rows) < 30:
        return {"error": "K线数量不足30根，无法计算信号"}
    from xuxiang import evaluate as xx_evaluate
    closes = [r["close"] for r in rows]
    md = macd(closes)
    turns = nine_turns(rows)
    peaks = find_peaks(rows)
    duosuo = find_duosuo(rows)
    trend = judge_trend(rows, md)
    exhaustion = check_exhaustion(rows, md, peaks)
    xx = xx_evaluate(rows)
    advice = build_advice(rows, md, trend, turns, peaks, duosuo, exhaustion, xx)
    return {
        "macd": md,
        "turns": turns,
        "turn_seq": _nine_seq(rows),  # 逐日九转计数，供前端标注1-9
        "peaks": peaks,
        "duosuo": duosuo,
        "trend": trend,
        "exhaustion": exhaustion,
        "xuxiang": xx,
        "advice": advice,
    }
