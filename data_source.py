# -*- coding: utf-8 -*-
"""K线数据获取 — 腾讯日线 + 新浪分钟线，均绕过系统代理。"""
import json
import re
import sys

import requests

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# 系统代理会劫持部分行情接口，这里显式关闭
SESSION = requests.Session()
SESSION.trust_env = False
HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"}

def to_market_code(code):
    """600519 -> sh600519, 000001 -> sz000001；bk0459 保持原样(东财板块指数)"""
    code = str(code).strip()
    if code.lower().startswith("bk"):
        return "bk" + code[2:].lower()
    if code.startswith(("sh", "sz", "bj")):
        return code
    if code.startswith(("6", "9")):
        return "sh" + code
    if code.startswith(("0", "3")):
        return "sz" + code
    if code.startswith(("4", "8")):
        return "bj" + code
    return "sh" + code


def get_daily(code, count=120, retries=3):
    """腾讯前复权日线。返回 [{date,open,close,high,low,volume}, ...]"""
    mc = to_market_code(code)
    data = {}
    for attempt in range(retries):
        try:
            r = SESSION.get(
                "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
                params={"param": "%s,day,,,%d,qfq" % (mc, count)},
                headers={"Referer": "https://gu.qq.com/", "User-Agent": "Mozilla/5.0"},
                timeout=15,
            )
            data = r.json().get("data", {}).get(mc, {})
            if data:
                break
        except Exception as e:
            print("daily retry %d %s: %s" % (attempt + 1, code, e))
    try:
        data = data or {}
        rows = data.get("qfqday") or data.get("day") or []
        result = []
        for item in rows:
            if len(item) >= 6:
                result.append({
                    "date": str(item[0])[:10],
                    "open": float(item[1]),
                    "close": float(item[2]),
                    "high": float(item[3]),
                    "low": float(item[4]),
                    "volume": float(item[5]),
                })
        if result:
            return result
    except Exception as e:
        print("daily error %s: %s" % (code, e))
    # 腾讯失败（偶发超时/限频）时切换东财前复权日线，再失败切新浪日线
    rows = get_daily_eastmoney(code, count)
    if rows:
        return rows
    return get_daily_sina(code, count)


def get_daily_sina(code, count=120):
    """新浪日线第三重兜底。scale=240 表示日K，数据不含复权但接口稳定。"""
    mc = to_market_code(code)
    try:
        r = SESSION.get(
            "https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_=/CN_MarketDataService.getKLineData",
            params={"symbol": mc, "scale": 240, "ma": "no", "datalen": str(count)},
            headers=HEADERS, timeout=15,
        )
        m = re.search(r"\(\s*(\[.*\])\s*\)", r.text, re.S)
        if not m:
            return []
        import json as _json
        items = _json.loads(m.group(1))
        result = []
        for it in items:
            result.append({"date": str(it["day"])[:10], "open": float(it["open"]),
                           "close": float(it["close"]), "high": float(it["high"]),
                           "low": float(it["low"]), "volume": float(it["volume"])})
        return result
    except Exception as e:
        print("sina daily error %s: %s" % (code, e))
        return []


def get_daily_eastmoney(code, count=120, retries=5):
    """东财前复权日线兜底。secid: 1=沪市 0=深市/北交所。带退避重试抗限频。"""
    import time as _time
    mc = to_market_code(code)
    secid = ("1." if mc.startswith("sh") else "0.") + mc[2:]
    for attempt in range(retries):
        try:
            r = SESSION.get(
                "https://push2his.eastmoney.com/api/qt/stock/kline/get",
                params={"secid": secid, "fields1": "f1,f2,f3,f4,f5",
                        "fields2": "f51,f52,f53,f54,f55,f56",
                        "klt": 101, "fqt": 1, "end": "20500101", "lmt": count,
                        "_": int(_time.time() * 1000)},  # 破缓存，避免限频时命中坏响应
                headers={"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"},
                timeout=15,
            )
            klines = (r.json().get("data") or {}).get("klines") or []
            result = []
            for line in klines:
                p = line.split(",")
                if len(p) >= 6:
                    result.append({"date": p[0][:10], "open": float(p[1]), "close": float(p[2]),
                                   "high": float(p[3]), "low": float(p[4]), "volume": float(p[5])})
            if result:
                return result
        except Exception as e:
            if attempt == retries - 1:
                print("eastmoney daily error %s: %s" % (code, e))
        _time.sleep(0.3 * (attempt + 1))  # 退避
    return []


def get_minute(code, scale=5, datalen=300):
    """新浪分钟线。scale: 5/15/30/60。"""
    mc = to_market_code(code)
    try:
        r = SESSION.get(
            "https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_=/CN_MarketDataService.getKLineData",
            params={"symbol": mc, "scale": str(scale), "ma": "no", "datalen": str(datalen)},
            headers=HEADERS,
            timeout=12,
        )
        m = re.search(r"\(\s*(\[.*\])\s*\)", r.text, re.S)
        if not m:
            return []
        rows = json.loads(m.group(1))
        result = []
        for item in rows:
            result.append({
                "date": item["day"],
                "open": float(item["open"]),
                "close": float(item["close"]),
                "high": float(item["high"]),
                "low": float(item["low"]),
                "volume": float(item.get("volume", 0)),
            })
        return result
    except Exception as e:
        print("minute error %s: %s" % (code, e))
        return []


def get_kline(code, period="day", count=120, minute_scale=5):
    if str(code).lower().startswith("bk"):
        # 东财板块指数：只支持日线，分钟线回落到当日实时(用日线代替)
        from eastmoney_peers import get_board_kline
        return get_board_kline(code, count)
    if period == "day":
        return get_daily(code, count)
    return get_minute(code, minute_scale, count)


def get_name(code):
    """从腾讯实时接口取名称；bk 前缀走东财板块名。"""
    mc = to_market_code(code)
    if mc.startswith("bk"):
        from eastmoney_peers import get_board_name
        return get_board_name(mc)
    try:
        r = SESSION.get(
            "https://qt.gtimg.cn/q=%s" % mc,
            headers={"Referer": "https://gu.qq.com/", "User-Agent": "Mozilla/5.0"},
            timeout=10,
        )
        r.encoding = "gbk"
        parts = r.text.split("~")
        if len(parts) > 1:
            return parts[1]
    except Exception:
        pass
    return code


if __name__ == "__main__":
    print("daily:", len(get_daily("600519", 60)))
    print("minute:", len(get_minute("600519", 5, 100)))
    print("name:", get_name("600519"))
