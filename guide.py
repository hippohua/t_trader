# -*- coding: utf-8 -*-
"""引导式做T —— 把做T口诀拆成四步可操作流程，最后生成作战卡。

四步：
  1. 日线定方向（顺势而为）：趋势 + 八诀相位 → 正T / 倒T / 震荡双向 / 观望
  2. 60分钟确认（多点共振）：周期是否一致，背离则降仓
  3. 15分钟找区间（同类相提）：日内高抛区 / 低吸区
  4. 5分钟定买卖点（衰竭为佳）：九转、尖尖、衰竭 → 当前是否可下手
  5. 作战卡：汇总四步结论 + 挂单价位 + 仓位 + 纪律清单

设计原则：
  - 每步只回答一个问题，结论明确可执行，不含模糊表述
  - 每步输出 context 供下一步使用，前端累积传递，后端无状态
  - 图表数据复用前端 klineOption（rows/md/marks），不另造轮子
  - 风控相位一票否决：日线再好，八诀处于派发/风险相位时不做正T
  - 本功能是指引而非自动交易，所有输出仅供参考，不构成投资建议
"""
from signals import analyze as sig_analyze
from data_source import get_daily, get_minute

RISK_PHASES = ("情绪顶", "派发", "派发警惕", "风险", "诱多")
BUY_PHASES = ("建仓", "吸筹", "拉升前")

STEP_META = {
    1: ("日线定方向", "day",
        "第一步：看日线趋势和八诀相位，决定今天做正T（先买后卖）、倒T（先卖后买）还是观望。方向错了，后面全错。"),
    2: ("60分钟确认", "min60",
        "第二步：用60分钟确认日线方向是否成立。两个周期一致才动手，背离就降仓或观望。"),
    3: ("15分钟找区间", "min15",
        "第三步：在15分钟上找当天的高抛区和低吸区——尖尖找尖尖，把挂单价格框出来。"),
    4: ("5分钟定买卖点", "min5",
        "第四步：切到5分钟看九转数字、尖尖和衰竭，确认当下是不是那个下手点。"),
    5: ("平仓作战卡", "card",
        "第五步：汇总前四步，算出止盈价、止损价和盈亏比，生成一张平仓作战卡——五步走完即平仓，不留隔夜仓。"),
}


def _safe_analyze(rows):
    if not rows or len(rows) < 30:
        return None
    try:
        a = sig_analyze(rows)
        return None if "error" in a else a
    except Exception:
        return None


def _atr(rows, n=14):
    """平均真实波幅（ATR），用于定止损缓冲。"""
    if not rows or len(rows) < 2:
        return 0.0
    trs = []
    for i in range(1, len(rows)):
        try:
            h = float(rows[i]["high"])
            l = float(rows[i]["low"])
            pc = float(rows[i - 1]["close"])
            trs.append(max(h - l, abs(h - pc), abs(l - pc)))
        except (KeyError, TypeError, ValueError):
            continue
    if not trs:
        return 0.0
    return round(sum(trs[-n:]) / min(n, len(trs)), 4)


def _chart(rows, a):
    """前端 klineOption 直接可用的图表数据。"""
    if not a:
        return {"rows": rows, "md": None, "marks": {}}
    return {
        "rows": rows,
        "md": a.get("macd"),
        "marks": {
            "turn_seq": a.get("turn_seq"),
            "peaks": a.get("peaks"),
            "duosuo": a.get("duosuo"),
        },
    }


def _base(step, code, name):
    title, period, instruction = STEP_META[step]
    return {"step": step, "code": code, "name": name,
            "title": title, "period": period, "instruction": instruction}


def step1(code, name, rows):
    """日线定方向。"""
    out = _base(1, code, name)
    a = _safe_analyze(rows)
    if not a:
        out["error"] = "日线数据不足30根，无法研判方向"
        return out

    trend = a["trend"]["trend"]
    xx = a["xuxiang"]
    phase = xx["phase"]
    score = a["advice"]["score"]

    if phase in RISK_PHASES:
        direction = "倒T"
        reason = "八诀相位【%s】属风控相位——先卖后买，降低持仓风险" % phase
    elif trend == "下行":
        direction = "倒T"
        reason = "日线趋势下行——优先倒T先卖后买，别急着加仓"
    elif trend == "上行":
        direction = "正T"
        reason = "日线趋势上行——可低吸做正T，或持有不动少折腾"
    else:
        direction = "震荡双向"
        reason = "震荡势——用分时均线/程序笼子高抛低吸，追涨容易左右打脸"

    out.update({
        "conclusion": "趋势【%s】+ 八诀相位【%s】→ 今日策略：%s。%s" % (
            trend, phase, direction, reason),
        "action": {
            "direction": direction, "trend": trend, "phase": phase,
            "phase_desc": xx["phase_desc"], "score": score,
            "advice": a["advice"]["action"],
        },
        "evidence": a["trend"]["reasons"][:4],
        "chart": _chart(rows, a),
        "context": {
            "direction": direction, "trend": trend, "phase": phase,
            "last_close": rows[-1]["close"], "day_score": score,
            "discipline": a["advice"]["discipline"][:5],
        },
    })
    return out


def step2(code, name, rows, ctx1):
    """60分钟确认。"""
    out = _base(2, code, name)
    a = _safe_analyze(rows)
    if not a:
        out["error"] = "60分钟数据不足30根，无法确认方向"
        return out

    trend60 = a["trend"]["trend"]
    day_trend = ctx1.get("trend", "震荡")
    day_dir = ctx1.get("direction", "观望")

    if trend60 == day_trend:
        confirmed, note = True, "60分钟与日线同向，方向确认——按日线策略执行"
    elif "震荡" in (trend60, day_trend):
        confirmed, note = True, "有一方为震荡，不构成冲突——可执行，但把仓位降到 1/3"
    else:
        confirmed, note = False, "周期背离：日线【%s】但60分钟【%s】——先观望，别硬做" % (day_trend, trend60)

    out.update({
        "conclusion": note,
        "action": {"confirmed": confirmed, "trend60": trend60,
                   "day_trend": day_trend, "direction": day_dir},
        "evidence": a["trend"]["reasons"][:4],
        "chart": _chart(rows, a),
        "context": {"confirmed": confirmed, "trend60": trend60, "note": note},
    })
    return out


def step3(code, name, rows, ctx1):
    """15分钟找高抛低吸区间。"""
    out = _base(3, code, name)
    a = _safe_analyze(rows)
    if not a:
        out["error"] = "15分钟数据不足30根，无法定位日内区间"
        return out

    cur = rows[-1]["close"]
    peaks = a.get("peaks") or []
    tops = [p["price"] for p in peaks if p["type"] == "top"][-3:]
    bots = [p["price"] for p in peaks if p["type"] == "bottom"][-3:]

    sell_zone = [round(min(tops), 3), round(max(tops), 3)] if tops else [
        round(cur * 1.012, 3), round(cur * 1.025, 3)]
    buy_zone = [round(min(bots), 3), round(max(bots), 3)] if bots else [
        round(cur * 0.975, 3), round(cur * 0.988, 3)]

    # 兜底：低吸区必须低于高抛区，否则按当前价上下重新划区
    if buy_zone[1] >= sell_zone[0]:
        buy_zone = [round(cur * 0.976, 3), round(cur * 0.990, 3)]
        sell_zone = [round(cur * 1.010, 3), round(cur * 1.024, 3)]

    direction = ctx1.get("direction", "震荡双向")
    plan = _close_plan(direction, buy_zone, sell_zone, cur, _atr(rows))
    if direction == "倒T":
        hint = "倒T：先在【高抛区 %.2f–%.2f】卖出底仓，等回落到【低吸区 %.2f–%.2f】买回" % (
            sell_zone[0], sell_zone[1], buy_zone[0], buy_zone[1])
    elif direction == "正T":
        hint = "正T：先在【低吸区 %.2f–%.2f】买入，等反弹到【高抛区 %.2f–%.2f】卖出" % (
            buy_zone[0], buy_zone[1], sell_zone[0], sell_zone[1])
    else:
        hint = "震荡双向：贴近低吸区买、贴近高抛区卖，不追中间价位"

    out.update({
        "conclusion": "15分钟日内区间：低吸 %.2f–%.2f ／ 高抛 %.2f–%.2f，现价 %.2f。%s" % (
            buy_zone[0], buy_zone[1], sell_zone[0], sell_zone[1], cur, hint),
        "action": {"sell_zone": sell_zone, "buy_zone": buy_zone,
                   "current": round(cur, 3), "direction": direction,
                   "peak_count": len(tops) + len(bots), "plan": plan},
        "evidence": ["高抛区取自近15分钟图的 %d 个尖顶，低吸区取自 %d 个尖底" % (len(tops), len(bots))],
        "chart": _chart(rows, a),
        "context": {"sell_zone": sell_zone, "buy_zone": buy_zone,
                    "current15": round(cur, 3), "atr15": _atr(rows),
                    "plan": plan},
    })
    return out


def step4(code, name, rows, ctx1, ctx3):
    """5分钟定买卖点。"""
    out = _base(4, code, name)
    a = _safe_analyze(rows)
    if not a:
        out["error"] = "5分钟数据不足30根，无法定位具体买点"
        return out

    cur = rows[-1]["close"]
    seq = a.get("turn_seq") or []
    score = a["advice"]["score"]
    exh = a.get("exhaustion")

    # 最近的高编号九转（≥5 才值得看）
    turns = []
    for i in range(max(0, len(seq) - 30), len(seq)):
        s = seq[i]
        if s and s.get("num", 0) >= 5:
            turns.append({"num": s["num"], "type": s["type"],
                          "date": rows[i]["date"], "price": round(rows[i]["close"], 3)})
    turns = turns[-3:]

    # 最近尖尖
    peaks = [{"type": p["type"], "date": p["date"], "price": round(p["price"], 3)}
             for p in (a.get("peaks") or [])[-4:]]

    signals = []
    for t in turns:
        signals.append({"kind": "九转%d" % t["num"],
                        "side": "sell" if t["type"] == "sell" else "buy",
                        "price": t["price"], "date": t["date"],
                        "desc": "%s 九转%d（%s结构）" % (
                            t["date"], t["num"], "卖出" if t["type"] == "sell" else "买入")})
    for p in peaks:
        signals.append({"kind": "尖顶" if p["type"] == "top" else "尖底",
                        "side": "sell" if p["type"] == "top" else "buy",
                        "price": p["price"], "date": p["date"],
                        "desc": "%s %s %.2f" % (
                            p["date"], "尖顶" if p["type"] == "top" else "尖底", p["price"])})
    if exh:
        signals.insert(0, {"kind": exh["type"], "side": "sell" if exh["direction"] == "sell" else "buy",
                           "price": round(exh["price"], 3), "date": exh["date"],
                           "desc": "%s：%s" % (exh["type"], "、".join(exh["conditions"][:2]))})

    if score <= -2:
        point, point_side = "低吸点已现", "buy"
    elif score >= 2:
        point, point_side = "高抛点已现", "sell"
    else:
        point, point_side = "等待信号", "none"

    zone = ctx3.get("buy_zone") if point_side == "buy" else ctx3.get("sell_zone")
    zone_hit = bool(zone and zone[0] <= cur <= zone[1])
    if point_side != "none" and zone_hit:
        verdict = "%s，且现价 %.2f 正落在%s区间——可以下手" % (
            point, cur, "低吸" if point_side == "buy" else "高抛")
    elif point_side != "none":
        verdict = "%s，但现价 %.2f 尚未进入%s区间——挂单等价，别追" % (
            point, cur, "低吸" if point_side == "buy" else "高抛")
    else:
        verdict = "5分钟暂无明确买卖信号（评分 %+d）——不动，等九转或尖尖出现" % score

    out.update({
        "conclusion": verdict,
        "action": {"point": point, "side": point_side, "score": score,
                   "current": round(cur, 3), "zone_hit": zone_hit,
                   "signals": signals[:8]},
        "evidence": ["评分 %+d（正分=卖出、负分=买入）；正分≥2 高抛、负分≤-2 低吸" % score],
        "chart": _chart(rows, a),
        "context": {"point": point, "side": point_side, "score5": score,
                    "zone_hit": zone_hit, "signals": signals[:4]},
    })
    return out


def _close_plan(direction, buy_zone, sell_zone, cur, atr):
    """由日内区间 + 15分钟ATR算出入场/止盈/止损，形成闭环平仓计划。"""
    if not buy_zone or not sell_zone or not cur:
        return None
    buy_mid = (buy_zone[0] + buy_zone[1]) / 2.0
    sell_mid = (sell_zone[0] + sell_zone[1]) / 2.0
    # 止损缓冲：0.8倍15分钟ATR，且不小于现价0.5%（防止低波动股止损过近被扫）
    buf = max((atr or 0) * 0.8, cur * 0.005)
    if direction == "倒T":
        entry = round(sell_mid, 3)
        tp = round(buy_mid, 3)
        sl = round(sell_zone[1] + buf, 3)
        side = "sell_first"
        verb, stop_verb = "买回", "买回止损"
    else:
        entry = round(buy_mid, 3)
        tp = round(sell_mid, 3)
        sl = round(max(0.01, buy_zone[0] - buf), 3)
        side = "buy_first"
        verb, stop_verb = "卖出", "止损卖出"
    risk = abs(entry - sl)
    reward = abs(tp - entry)
    rr = round(reward / risk, 2) if risk > 0 else 0.0
    return {
        "close_side": side,
        "entry": entry,
        "take_profit": tp,
        "stop_loss": sl,
        "risk_reward": rr,
        "buffer": round(buf, 3),
        "buffer_basis": "15分钟ATR14×0.8 与现价0.5%取大",
        "close_rules": [
            "止盈平仓：触及 %.2f 元立即%s，本轮了结，不贪最后一口" % (tp, verb),
            "止损平仓：触及 %.2f 元立即%s，认错离场，不扛单不摊薄" % (sl, stop_verb),
            "时间平仓：五步走完即平仓，14:50 前无条件了结，不留隔夜仓",
            "价位横盘不动：临近收盘按现价平掉，做T不做成波段",
        ],
    }


def step5(code, name, ctx):
    """生成平仓作战卡：汇总四步 + 止盈止损 + 平仓规则。"""
    out = _base(5, code, name)
    s1, s2, s3, s4 = (ctx.get("step%d" % i, {}) for i in range(1, 5))

    direction = s1.get("direction", "观望")
    confirmed = s2.get("confirmed", False)
    trend = s1.get("trend", "—")
    phase = s1.get("phase", "—")
    sell_zone = s3.get("sell_zone", [])
    buy_zone = s3.get("buy_zone", [])
    cur = s3.get("current15", s1.get("last_close", 0))
    side = s4.get("side", "none")
    zone_hit = s4.get("zone_hit", False)
    plan = s3.get("plan") or _close_plan(
        direction, buy_zone, sell_zone, cur, s3.get("atr15", 0))

    if not confirmed:
        position, warning = "观望 / 最多 1/4 仓", "周期背离，先把风险放第一位"
    elif phase in RISK_PHASES:
        position, warning = "1/4 仓，只减不加", "八诀风控相位，不做正T加仓"
    elif direction == "震荡双向":
        position, warning = "1/3 仓，来回做差价", "震荡势别追涨，够手续费就走"
    else:
        position, warning = "1/3 仓，按计划进出", "方向确认，严格执行价位"

    checklist = [
        "方向：%s（日线%s + 八诀【%s】）" % (direction, trend, phase),
        "确认：60分钟%s" % ("同向" if confirmed else "背离，降仓"),
        "低吸区：%.2f – %.2f" % tuple(buy_zone) if buy_zone else "低吸区：未定",
        "高抛区：%.2f – %.2f" % tuple(sell_zone) if sell_zone else "高抛区：未定",
        "5分钟状态：%s（%s）" % (s4.get("point", "—"), "价位已到" if zone_hit else "价位未到，挂单等"),
    ]
    if plan:
        first = "先卖后买" if plan["close_side"] == "sell_first" else "先买后卖"
        checklist.insert(1, "开仓：%.2f 元（%s）" % (plan["entry"], first))
        checklist.insert(2, "止盈 %.2f ／ 止损 %.2f ／ 盈亏比 %.2f" % (
            plan["take_profit"], plan["stop_loss"], plan["risk_reward"]))
        checklist.append("平仓：五步走完即平仓，14:50 前无条件了结")

    discipline = list(s1.get("discipline") or [])
    for d in [
        "进出金额要相等，不是股数；差价不够买回就先留着凑数",
        "有差价、够手续费就算成功，不贪",
        "手气不好不要乱动；每次成交都是独立事件",
        "触及止损立刻认错，不扛单、不补仓摊薄成本",
        "五步走完即平仓，绝不把做T做成隔夜波段",
    ]:
        if d not in discipline:
            discipline.append(d)

    tail = " ／ 止盈 %.2f ／ 止损 %.2f" % (
        plan["take_profit"], plan["stop_loss"]) if plan else ""
    out.update({
        "conclusion": "平仓作战卡已生成：%s ／ 仓位 %s ／ %s%s" % (
            direction, position, warning, tail),
        "action": {
            "direction": direction, "position": position, "warning": warning,
            "sell_zone": sell_zone, "buy_zone": buy_zone, "current": cur,
            "side": side, "zone_hit": zone_hit,
            "checklist": checklist, "discipline": discipline[:10],
            "plan": plan,
        },
        "context": {},
    })
    return out


def run_step(step, code, name, ctx=None):
    """按步分发。ctx: {step1:{...}, step2:{...}, ...}，前端累积传递。"""
    ctx = ctx or {}
    if step == 1:
        rows = get_daily(code, 120)
        return step1(code, name, rows)
    if step == 2:
        rows = get_minute(code, 60, 300)
        return step2(code, name, rows, ctx.get("step1", {}))
    if step == 3:
        rows = get_minute(code, 15, 300)
        return step3(code, name, rows, ctx.get("step1", {}))
    if step == 4:
        rows = get_minute(code, 5, 300)
        return step4(code, name, rows, ctx.get("step1", {}), ctx.get("step3", {}))
    if step == 5:
        return step5(code, name, ctx)
    return {"error": "未知步骤: %s" % step}
