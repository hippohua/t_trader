# -*- coding: utf-8 -*-
"""东财板块驱动的同类标的动态映射 —— 结构化数据，零幻觉。

链路：个股代码 → 东财所属板块(行业/概念) → 板块指数 + 同板块成分股 + 相关ETF

设计要点：
- 板块指数用 bk 前缀（如 bk0459），data_source 识别后走东财K线接口，
  于是 index/etf/peers 的相关性全部来自真实板块归属，而非静态猜测。
- 过滤地域板块和宽泛属性板块（融资融券、沪股通等），它们不代表行业相关性。
- ETF 通过东财搜索接口 + 板块名词典匹配，只认 A 股场内 ETF。
- 结果内存缓存 30 分钟，避免重复请求。
"""
import sys
import time

import requests

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

SESSION = requests.Session()
SESSION.trust_env = False  # 系统代理会劫持行情接口
HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"}

_CACHE = {}
CACHE_TTL = 1800

SUGGEST_TOKEN = "D43BF722C8E33BDC906FB84D85E326E8"

# 这些板块不代表行业/产业链相关性，选板块时排除
IGNORE_WORDS = (
    "板块", "融资融券", "转融券", "沪股通", "深股通", "港股通", "AH股",
    "MSCI", "富时", "标普", "标准普尔", "QFII", "机构重仓", "基金重仓",
    "社保重仓", "预盈预增", "预亏预减", "股权激励", "回购", "高送转",
    "高价股", "低价股", "创业板综", "上证180", "上证380", "上证50",
    "中证500", "沪深300", "深证100", "深成指", "科创板", "注册制",
    "送转", "次新股", "ST股", "举牌", "股权转让", "参股", "创投",
)

# 板块名 → ETF 搜索候选词（东财板块名往往不是 ETF 的命名口径）
ETF_SYNONYMS = {
    "元件": ["电子", "电子ETF"],
    "印制电路板": ["电子", "PCB", "电子ETF"],
    "电子元件": ["电子", "电子ETF"],
    "光学光电子": ["电子", "电子ETF"],
    "消费电子": ["消费电子", "电子"],
    "半导体": ["芯片", "半导体"],
    "集成电路": ["芯片", "半导体"],
    "芯片": ["芯片", "半导体"],
    "软件": ["软件", "计算机"],
    "计算机": ["计算机", "软件"],
    "通信": ["通信", "5G"],
    "光模块": ["通信", "算力"],
    "医药": ["医药", "医疗"],
    "医疗": ["医疗", "医药"],
    "生物": ["生物医药", "医药"],
    "新能源": ["新能源车", "新能源"],
    "锂电": ["锂电池", "新能源车"],
    "电池": ["锂电池", "新能源车"],
    "光伏": ["光伏", "太阳能"],
    "军工": ["军工", "国防"],
    "证券": ["证券", "券商"],
    "银行": ["银行", "银行ETF"],
    "银行Ⅱ": ["银行", "银行ETF"],
    "银行Ⅲ": ["银行", "银行ETF"],
    "保险": ["保险"],
    "地产": ["地产", "房地产"],
    "煤炭": ["煤炭"],
    "有色": ["有色", "有色金属"],
    "黄金": ["黄金"],
    "电力": ["电力"],
    "家电": ["家电"],
    "白酒": ["白酒", "食品饮料"],
    "食品": ["食品饮料", "消费"],
    "汽车": ["汽车", "新能源车"],
    "机械": ["机械", "高端装备"],
    "化工": ["化工"],
}


def _cached(key, fn, fail_ttl=30):
    """成功结果缓存 CACHE_TTL，失败结果(None/空)只缓存 fail_ttl 秒。

    接口偶发抖动时若把 None 缓存 30 分钟，ETF 会长期空白——失败必须短缓存。"""
    now = time.time()
    hit = _CACHE.get(key)
    if hit:
        ttl = CACHE_TTL if hit[1] else fail_ttl
        if now - hit[0] < ttl:
            return hit[1]
    val = fn()
    _CACHE[key] = (now, val)
    return val


def _secid(code):
    code = str(code).strip()
    if code.startswith(("sh", "sz", "bj")):
        prefix, num = code[:2], code[2:]
    else:
        prefix = "sh" if code.startswith(("6", "9")) else ("sz" if code.startswith(("0", "3")) else "bj")
        num = code
    # 东财 secid: 1=沪市, 0=深市/北交所
    return ("1." if prefix == "sh" else "0.") + num


def _market_code(code):
    code = str(code)
    return ("sh" if code.startswith(("5", "6", "9")) else "sz") + code


def _ignored(name):
    return any(w in name for w in IGNORE_WORDS)


def get_boards(code):
    """个股所属板块 [(东财板块代码, 板块名), ...]，已过滤无关板块。"""
    def fetch():
        try:
            r = SESSION.get(
                "https://push2.eastmoney.com/api/qt/slist/get",
                params={"spt": 3, "fltt": 2, "invt": 2, "fields": "f12,f13,f14,f3",
                        "secid": _secid(code), "pn": 1, "np": 1, "pz": 50},
                headers=HEADERS, timeout=10,
            )
            diff = (r.json().get("data") or {}).get("diff") or []
            out = []
            for d in diff:
                bk, name = str(d.get("f12", "")), str(d.get("f14", ""))
                if bk.startswith("BK") and name and not _ignored(name):
                    out.append((bk, name))
            return out
        except Exception as e:
            print("eastmoney boards error %s: %s" % (code, e))
            return []
    return _cached("boards:" + str(code), fetch)


def get_board_kline(bk_code, count=120):
    """板块指数K线。bk_code 形如 bk0459 / BK0459。"""
    bk = bk_code.upper()
    def fetch():
        try:
            r = SESSION.get(
                "https://push2his.eastmoney.com/api/qt/stock/kline/get",
                params={"secid": "90." + bk, "fields1": "f1,f2,f3,f4,f5",
                        "fields2": "f51,f52,f53,f54,f55,f56",
                        "klt": 101, "fqt": 1, "end": "20500101", "lmt": count},
                headers=HEADERS, timeout=12,
            )
            klines = (r.json().get("data") or {}).get("klines") or []
            rows = []
            for line in klines:
                p = line.split(",")
                if len(p) >= 6:
                    rows.append({"date": p[0][:10], "open": float(p[1]),
                                 "close": float(p[2]), "high": float(p[3]),
                                 "low": float(p[4]), "volume": float(p[5])})
            return rows
        except Exception as e:
            print("eastmoney kline error %s: %s" % (bk, e))
            return []
    return _cached("kline:%s:%d" % (bk, count), fetch)


def get_board_name(bk_code):
    # 先查板块K线接口返回的名称（最准，且与K线同源）
    try:
        r = SESSION.get(
            "https://push2his.eastmoney.com/api/qt/stock/kline/get",
            params={"secid": "90." + bk_code.upper(), "fields1": "f1,f2,f3,f4,f5",
                    "fields2": "f51,f52", "klt": 101, "fqt": 1,
                    "end": "20500101", "lmt": 1},
            headers=HEADERS, timeout=10,
        )
        name = (r.json().get("data") or {}).get("name")
        if name:
            return name
    except Exception:
        pass
    return bk_code.upper()


def get_board_stocks(bk_code, exclude_code="", limit=5):
    """板块成分股按成交额降序 [(代码, 名称), ...]。"""
    bk = bk_code.upper()
    def fetch():
        try:
            r = SESSION.get(
                "https://push2.eastmoney.com/api/qt/clist/get",
                params={"pn": 1, "pz": 40, "po": 1, "np": 1, "fltt": 2,
                        "invt": 2, "fid": "f6", "fs": "b:" + bk, "fields": "f12,f14,f6"},
                headers=HEADERS, timeout=12,
            )
            diff = (r.json().get("data") or {}).get("diff") or []
            out = []
            for d in diff:
                c = str(d.get("f12", ""))
                if c and c != str(exclude_code) and len(c) == 6:
                    out.append((c, str(d.get("f14", ""))))
            return out
        except Exception as e:
            print("eastmoney stocks error %s: %s" % (bk, e))
            return []
    return _cached("stocks:%s" % bk, fetch)[:limit]


def search_etf(keywords):
    """用候选词搜 A 股场内 ETF，返回 (带市场前缀代码, 名称) 或 None。"""
    if isinstance(keywords, str):
        keywords = [keywords]
    for kw in keywords:
        def fetch(kw=kw):
            last_err = None
            for _ in range(2):  # 偶发超时/空返回，重试一次
                try:
                    r = SESSION.get(
                        "https://searchapi.eastmoney.com/api/suggest/get",
                        params={"input": kw, "type": 14, "token": SUGGEST_TOKEN, "count": 15},
                        headers=HEADERS, timeout=10,
                    )
                    data = (r.json().get("QuotationCodeTable") or {}).get("Data") or []
                    for d in data:
                        code, name = str(d.get("Code", "")), str(d.get("Name", ""))
                        if (d.get("Classify") == "Fund" and "ETF" in name.upper()
                                and code.isdigit() and len(code) == 6):
                            return (_market_code(code), name)
                    return None
                except Exception as e:
                    last_err = e
            print("eastmoney etf search error %s: %s" % (kw, last_err))
            return None
        hit = _cached("etf:" + kw, fetch)
        if hit:
            return hit
    return None


def dynamic_recommend(code, name=""):
    """动态生成同类标的推荐；数据不足时返回 None 让调用方回落。"""
    boards = get_boards(code)
    if not boards:
        return None

    main_bk, main_name = boards[0]
    peers = get_board_stocks(main_bk, code, limit=5)
    if not peers:
        return None

    # ETF 搜索词：板块原名 + 去罗马数字后缀 + 词典同义词，逐个尝试
    keywords = []
    for _, bname in boards[:4]:
        keywords.append(bname)
        import re
        clean = re.sub(r"[ⅠⅡⅢⅣⅤ]+$", "", bname).strip()
        if clean and clean != bname:
            keywords.append(clean)
        keywords.extend(ETF_SYNONYMS.get(bname, []))
        keywords.extend(ETF_SYNONYMS.get(clean, []))
    # 去重保序
    keywords = list(dict.fromkeys(keywords))
    etf = search_etf(keywords)

    return {
        "sector": main_name,
        "index_code": "bk" + main_bk[2:].lower(),
        "index_name": main_name + "指数",
        "etf_code": etf[0] if etf else "",
        "etf_name": etf[1] if etf else "",
        "peers": [{"code": c, "name": n} for c, n in peers],
        "dynamic": True,
    }


if __name__ == "__main__":
    for c in ("603228", "002460", "300476", "000001"):
        print(c, dynamic_recommend(c))
