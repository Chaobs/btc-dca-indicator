#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
比特币定投指标看板 - 后端服务 (零依赖，仅使用 Python 标准库)

功能:
  1. 从 Binance 公共数据接口获取 BTC 实时价格与近 200 天日线收盘价，
     计算 Ahr999 囤币指标 (ahr999 = (现价/200日定投成本) * (现价/指数增长估值))。
        - 200日定投成本 = 近 200 天收盘价的几何均值
        - 指数增长估值   = 10^(A * log10(币龄天数) - B)，币龄自 2009-01-03 起算
        - 2026 年最新拟合参数 A=5.6789, B=16.4732 (R^2=0.9615, 2026-04-24 拟合)
          (九神原始 2019 参数: A=5.84, B=17.01，可作为对照)
  2. MVRV Z-Score 采用"免费计算"方案 (标准全历史口径，与 0/7 阈值匹配)：
      MVRV Z-Score = (市值 - 已实现市值) / 市值标准差(全历史)
      - 市值与全历史序列: 免费, blockchain.info (免 Key, 已验证)
      - 已实现市值: 经 config.json 配置的免费 Key 获取 (Glassnode/CryptoQuant/Santiment)
      另提供 LookIntoBitcoin 免费图表爬取作为免 Key 兜底 (实验性)。
  3. 依据 Ahr999 与 MVRV Z-Score 给出定投/止盈建议。

数据源:
  - 行情:    Binance / OKX 公共接口 (免密钥, 国内可达)
  - MVRV:    免费计算 = Santiment 免费市值 + 配置的已实现市值 Key
              (Glassnode 免费 Community Key / CryptoQuant 免费 Key / Santiment Key)
              兜底: LookIntoBitcoin 免费图表爬取 (实验性)
  - 注: 2026-07 起 BGeometrics(404)、Bitbo/CoinMetrics/Glassnode 等均需 Key；
        Santiment 免费档 realized_value_usd 仅开放滞后 1 年窗口，故改为自行计算。

运行:
  python server.py
  然后浏览器打开 http://127.0.0.1:8000
"""

import http.server
import json
import math
import os
import re
import statistics
import ssl
import sys
import time
import datetime
import urllib.request
import urllib.error
import urllib.parse
from functools import lru_cache

# --------------------------------------------------------------------------- #
# 配置
# --------------------------------------------------------------------------- #
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(BASE_DIR, ".cache")
PID_FILE = os.path.join(BASE_DIR, ".server.pid")
PORT = 8000

GENESIS = datetime.date(2009, 1, 3)

# 指数增长估值幂律拟合参数 (币龄天数 -> 估值)
TREND_A = 5.6789   # 2026-04-24 最新拟合
TREND_B = 16.4732
# 九神原始参数 (2019): TREND_A = 5.84, TREND_B = 17.01

# Ahr999 阈值
AHR999_BOTTOM = 0.45   # 抄底线
AHR999_TOP = 1.2       # 定投止盈线

# MVRV Z-Score 阈值
MVRV_LOW = 0.0         # 低估参考线
MVRV_HIGH = 7.0        # 高估参考线

# 抓取超时 (秒)
HTTP_TIMEOUT = 25

# 缓存 TTL (秒)
PRICE_TTL = 60          # 价格短时缓存，允许刷新
MVRV_TTL = 3600         # MVRV 每日仅抓取一次 (契合免费 10 次/小时额度)

BINANCE_HOSTS = [
    "https://data-api.binance.vision",
    "https://api.binance.com",
    "https://api1.binance.com",
]
# MVRV Z-Score 数据源 (标准全历史口径)
# 市值(当前+全历史标准差): 免费, blockchain.info (免 Key, 已验证)
# 已实现市值: 经 config.json 配置的免费 Key 获取 (Glassnode/CryptoQuant/Santiment)
# 手动录入: config.json 的 manual_mvrv 字段 (用户从 coinglass 等图表读取后填入, 零配置零 Key 最准确)
BLOCKCHAIN_MC_URL = "https://api.blockchain.info/charts/market-cap?format=json&timespan=all"
COINGLASS_URL = "https://open-api.coinglass.com/api/pro/v1/indices/mvrv-z-score"

UA = {"User-Agent": "Mozilla/5.0 (btc-dca-indicator)"}

# --------------------------------------------------------------------------- #
# 工具函数
# --------------------------------------------------------------------------- #
def log(msg):
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def fetch_json(url, timeout=HTTP_TIMEOUT, headers=None, data=None):
    """GET/POST 通用 JSON 抓取。data 非空则为 POST。"""
    req = urllib.request.Request(url, data=data, headers=headers or UA)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
    return json.loads(raw)


def fetch_text(url, timeout=HTTP_TIMEOUT, headers=None):
    """抓取纯文本 (用于爬取图表页)。"""
    req = urllib.request.Request(url, headers=headers or UA)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "ignore")


def _cache_path(kind):
    os.makedirs(CACHE_DIR, exist_ok=True)
    return os.path.join(CACHE_DIR, f"{kind}_cache.json")


def load_cache(kind):
    try:
        with open(_cache_path(kind), "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def save_cache(kind, data):
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(_cache_path(kind), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    except Exception as e:
        log(f"写缓存失败 {kind}: {e}")


# --------------------------------------------------------------------------- #
# Binance: 价格 + 200 日定投成本 + Ahr999
# --------------------------------------------------------------------------- #
def _compute_ahr999(price, closes, source):
    """根据价格与收盘价序列计算 Ahr999 各分量。"""
    if len(closes) < 2:
        raise ValueError("K线数据不足")
    log_closes = [math.log(c) for c in closes if c > 0]
    geo_mean_200 = math.exp(sum(log_closes) / len(log_closes))
    today = datetime.date.today()
    age_days = max((today - GENESIS).days, 1)
    trend = 10 ** (TREND_A * math.log10(age_days) - TREND_B)
    ahr999 = (price / geo_mean_200) * (price / trend)
    return {
        "price": round(price, 2),
        "ma200": round(geo_mean_200, 2),
        "trend": round(trend, 2),
        "age_days": age_days,
        "ahr999": round(ahr999, 4),
        "source": source,
    }


def get_binance_metrics():
    """返回 (dict, error)。依次尝试多个数据源 (Binance / OKX)，任一成功即返回。
    dict 含 price/ma200/trend/ahr999/age_days。"""
    last_err = None

    def try_binance():
        for host in BINANCE_HOSTS:
            try:
                price_url = f"{host}/api/v3/ticker/price?symbol=BTCUSDT"
                price = float(fetch_json(price_url)["price"])
                klines_url = f"{host}/api/v3/klines?symbol=BTCUSDT&interval=1d&limit=200"
                klines = fetch_json(klines_url)
                closes = [float(row[4]) for row in klines if row and len(row) > 4]
                return _compute_ahr999(price, closes, host)
            except Exception as e:
                log(f"Binance 抓取失败 {host}: {e}")
                continue
        raise RuntimeError("Binance 所有节点均不可用")

    def try_okx():
        host = "https://www.okx.com"
        try:
            t = fetch_json(f"{host}/api/v5/market/ticker?instId=BTC-USDT")
            price = float(t["data"][0]["last"])
            k = fetch_json(f"{host}/api/v5/market/candles?instId=BTC-USDT&bar=1D&limit=200")
            closes = [float(row[4]) for row in k["data"] if row and len(row) > 4]
            return _compute_ahr999(price, closes, host)
        except Exception as e:
            raise RuntimeError(f"OKX 抓取失败: {e}")

    sources = [("Binance", try_binance), ("OKX", try_okx)]
    for name, fn in sources:
        try:
            return fn(), None
        except Exception as e:
            last_err = f"{name}: {e}"
            log(f"{name} 源不可用: {e}")
            continue
    return None, f"所有数据源均不可用: {last_err}"


# --------------------------------------------------------------------------- #
# MVRV Z-Score: 免费计算方案 (2026-07 更新)
#
# 关键发现: 所有商业源的"已实现市值(Realized Cap)"均已付费墙——
#   BGeometrics 下线(404); Bitbo/CoinMetrics/Glassnode/CryptoQuant 均需 Key;
#   Santiment 免费档的 realized_value_usd 仅开放滞后 1 年的滚动窗口(拿不到当天值)。
# 因此采用"自己计算"方案, 标准全历史口径:
#   MVRV Z-Score = (MarketCap - RealizedCap) / sigma(MarketCap_全历史)
#   - MarketCap(最新) 与 全历史序列(用于 sigma): 免费, blockchain.info (免 Key, 已验证)
#   - RealizedCap(最新): 经 config.json 配置的免费 Key 获取
#       glassnode_api_key  : Glassnode 免费 Community Key -> market/realized_cap
#       cryptoquant_api_key: CryptoQuant 免费 Basic Key -> btc/market-data/capitalization(realized_cap 字段)
#       santiment_api_key  : Santiment 付费 Key -> realized_value_usd
# 另提供 LookIntoBitcoin 免费图表爬取作为免 Key 兜底(实验性, 取决于网络可达性)。
# --------------------------------------------------------------------------- #
SANTIMENT_URL = "https://api.santiment.net/graphql"
MC_STD_TTL = 86400    # 市值标准差 24h 缓存 (全历史 sigma 几乎每日不变)

VALUE_KEYS = [
    "value", "val", "v", "zscore", "z_score", "zScore", "mvrv", "mvrvZScore",
    "mvrv_z_score", "mvrvZ", "score", "zscore_value", "close", "price",
]
DATE_KEYS = ["date", "time", "timestamp", "datetime", "t", "day", "ts"]
LIST_KEYS = ["data", "series", "items", "result", "results", "values", "points", "rows"]


def _to_number(v):
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v)
        except ValueError:
            return None
    return None


def _to_str(v):
    if isinstance(v, str):
        return v
    if isinstance(v, (int, float)):
        return str(v)
    return None


def _pick_record(records):
    if not records:
        return None
    dated = []
    for r in records:
        if isinstance(r, dict):
            for k in DATE_KEYS:
                if k in r and _to_str(r[k]):
                    dated.append((_to_str(r[k]), r))
                    break
    if dated:
        dated.sort(key=lambda x: x[0])
        return dated[-1][1]
    last = records[-1]
    if isinstance(last, (int, float)):
        return last
    return last if isinstance(last, dict) else None


def _find_value_date(d):
    val = None
    for k in VALUE_KEYS:
        if k in d:
            v = _to_number(d[k])
            if v is not None:
                val = v
                break
    if val is None:
        for k, v in d.items():
            n = _to_number(v)
            if n is not None and any(h in k.lower() for h in ("z", "mvrv", "value", "score")):
                val = n
                break
    dt = None
    for k in DATE_KEYS:
        if k in d:
            s = _to_str(d[k])
            if s:
                dt = s
                break
    return val, dt


def parse_mvrv(obj):
    """鲁棒解析 MVRV 响应, 返回 (value, date)。兼容多种结构。"""
    if obj is None:
        return None, None
    if isinstance(obj, (int, float)):
        return float(obj), None
    if isinstance(obj, list):
        rec = _pick_record(obj)
        if isinstance(rec, (int, float)):
            return float(rec), None
        if isinstance(rec, dict):
            return _find_value_date(rec)
        return None, None
    if isinstance(obj, dict):
        for lk in LIST_KEYS:
            if lk in obj and obj[lk]:
                v = obj[lk]
                if isinstance(v, list):
                    rec = _pick_record(v)
                    if isinstance(rec, (int, float)):
                        return float(rec), None
                    if isinstance(rec, dict):
                        val, dt = _find_value_date(rec)
                        if val is not None:
                            return val, dt
                elif isinstance(v, dict):
                    val, dt = _find_value_date(v)
                    if val is not None:
                        return val, dt
        for dk in ("result", "metric", "item", "payload"):
            if dk in obj and isinstance(obj[dk], dict):
                val, dt = _find_value_date(obj[dk])
                if val is not None:
                    return val, dt
        return _find_value_date(obj)
    return None, None


def load_config():
    """读取 MVRV 数据源的 API Key 配置。

    优先级: 环境变量 GLASSNODE_API_KEY / CRYPTOQUANT_API_KEY / SANTIMENT_API_KEY
            / COINGLASS_API_KEY  >  config.json。
    若 config.json 不存在, 生成含说明的模板文件。
    """
    cfg = {}
    env_map = {
        "glassnode_api_key": "GLASSNODE_API_KEY",
        "cryptoquant_api_key": "CRYPTOQUANT_API_KEY",
        "santiment_api_key": "SANTIMENT_API_KEY",
        "coinglass_api_key": "COINGLASS_API_KEY",
    }
    for k, env in env_map.items():
        ev = os.environ.get(env)
        if ev:
            cfg[k] = ev.strip()

    pp = os.path.join(BASE_DIR, "config.json")
    if os.path.exists(pp):
        try:
            j = json.load(open(pp, encoding="utf-8"))
            for k in env_map:
                if j.get(k):
                    cfg[k] = str(j[k]).strip()
            # 手动录入的 MVRV Z-Score (float 或 null)
            if "manual_mvrv" in j and j["manual_mvrv"] not in (None, ""):
                try:
                    cfg["manual_mvrv"] = float(j["manual_mvrv"])
                except (TypeError, ValueError):
                    pass
        except Exception as e:
            log("读取 config.json 失败: " + str(e))
    else:
        try:
            with open(pp, "w", encoding="utf-8") as f:
                json.dump({
                    "_comment": "MVRV Z-Score 获取方案(优先级从高到低): "
                                "① manual_mvrv: 你从 coinglass.com/zh/pro/i/bitcoin-mvrv-zscore 等图表读取的当日值, "
                                "直接填入即零配置零Key最准确(网页上也可手动录入并保存); "
                                "② 自动计算: 市值来自 blockchain.info(免Key), 已实现市值需免费 Key——"
                                "推荐 CryptoQuant 免费 Basic Key (https://cryptoquant.com/ 注册即得, 免费档含 API 50次/天, "
                                "端点 market-data/capitalization 含 realized_cap), 填入 cryptoquant_api_key; "
                                "备选 santiment_api_key(付费)、glassnode_api_key(需 $999/月 Professional, 免费档无 API)。 "
                                "③ coinglass_api_key: 若你有 Coinglass Pro Key 可直出。也可设置环境变量 GLASSNODE_API_KEY 等。",
                    "manual_mvrv": None,
                    "glassnode_api_key": "",
                    "cryptoquant_api_key": "",
                    "santiment_api_key": "",
                    "coinglass_api_key": "",
                }, f, indent=2, ensure_ascii=False)
            log("已生成 config.json 模板")
        except Exception:
            pass
    return cfg


def _santiment_query(metric, frm, to, api_key=None):
    q = ("{ getMetric(metric: \"%s\") { timeseriesData(slug: \"bitcoin\", "
         "from: \"%s\", to: \"%s\", interval: \"1d\") { datetime value } } }"
         % (metric, frm, to))
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    return fetch_json(SANTIMENT_URL, timeout=HTTP_TIMEOUT, headers=headers,
                      data=json.dumps({"query": q}).encode("utf-8"))


def get_marketcap_blockchain():
    """(mc_now, mc_std, error) 免费免 Key (blockchain.info 市值历史)。
    mc_std = 市值的(样本)标准差, 用于 MVRV Z-Score 分母。"""
    cached = load_cache("mcstd")
    now = time.time()
    if cached and (now - cached.get("fetched_at", 0)) < MC_STD_TTL and cached.get("std") is not None:
        return cached["mc"], cached["std"], None
    try:
        data = fetch_json(BLOCKCHAIN_MC_URL)
        vals = [p["y"] for p in data.get("values", []) if isinstance(p, dict) and p.get("y") is not None]
        if len(vals) < 30:
            raise ValueError("市值历史数据不足(%d点)" % len(vals))
        mc_now = vals[-1]
        std = statistics.pstdev(vals)
        save_cache("mcstd", {"mc": mc_now, "std": std, "fetched_at": now})
        return mc_now, std, None
    except Exception as e:
        if cached and cached.get("std") is not None:
            return cached["mc"], cached["std"], str(e) + " (用过期缓存)"
        return None, None, str(e)


def get_realized_cap_glassnode(api_key):
    url = ("https://api.glassnode.com/v1/metrics/market/realized_cap"
           "?a=BTC&f=24h&i=24h&api_key=" + urllib.parse.quote(api_key, safe=""))
    data = fetch_json(url)
    if isinstance(data, list) and data:
        last = data[-1]
        return float(last["v"]), last.get("t")
    if isinstance(data, dict) and data.get("v") is not None:
        return float(data["v"]), data.get("t")
    if isinstance(data, dict) and data.get("error"):
        raise ValueError("Glassnode: " + str(data["error"]))
    raise ValueError("Glassnode 响应无法解析: " + json.dumps(data)[:200])


def get_realized_cap_cryptoquant(api_key):
    # 正确端点: /v1/btc/market-data/capitalization, realized_cap 是其返回字段之一
    # (不存在独立的 /v1/btc/realized-cap 端点)
    url = "https://api.cryptoquant.com/v1/btc/market-data/capitalization?window=day&limit=1"
    headers = {"Authorization": "Bearer " + api_key, "Content-Type": "application/json"}
    data = fetch_json(url, headers=headers)
    res = data.get("result") if isinstance(data, dict) else None
    if isinstance(res, list) and res:
        item = res[0]
        if isinstance(item, dict) and item.get("realized_cap") is not None:
            return float(item["realized_cap"]), item.get("end_time") or item.get("start_time")
    if isinstance(data, dict) and data.get("error"):
        raise ValueError("CryptoQuant: " + str(data["error"]))
    raise ValueError("CryptoQuant 响应无法解析: " + json.dumps(data)[:200])


def get_realized_cap_santiment(api_key):
    to = datetime.datetime.utcnow().strftime("%Y-%m-%dT00:00:00Z")
    frm = (datetime.datetime.utcnow() - datetime.timedelta(days=7)).strftime("%Y-%m-%dT00:00:00Z")
    data = _santiment_query("realized_value_usd", frm, to, api_key)
    ts = (data.get("data", {}) or {}).get("getMetric", {}) or {}
    ts = ts.get("timeseriesData") or []
    ts = [p for p in ts if isinstance(p, dict) and p.get("value") is not None]
    if not ts:
        errs = data.get("errors")
        if isinstance(errs, list) and errs:
            raise ValueError("Santiment: " + str(errs[0].get("message", "")))
        raise ValueError("Santiment realized_value_usd 无数据(免费档受限)")
    last = ts[-1]
    return float(last["value"]), last.get("datetime")


def get_realized_cap():
    """(rc, date, error) 尝试配置的 Keyed 源。"""
    cfg = load_config()
    sources = []
    if cfg.get("glassnode_api_key"):
        sources.append(("Glassnode", lambda k=cfg["glassnode_api_key"]: get_realized_cap_glassnode(k)))
    if cfg.get("cryptoquant_api_key"):
        sources.append(("CryptoQuant", lambda k=cfg["cryptoquant_api_key"]: get_realized_cap_cryptoquant(k)))
    if cfg.get("santiment_api_key"):
        sources.append(("Santiment", lambda k=cfg["santiment_api_key"]: get_realized_cap_santiment(k)))
    if not sources:
        return None, None, ("未配置已实现市值 API Key。推荐申请 CryptoQuant 免费 Basic Key: "
                            "https://cryptoquant.com/ (注册即得, 免费档含 API 50次/天, "
                            "端点 btc/market-data/capitalization 含 realized_cap), 填入 config.json 的 cryptoquant_api_key。\n"
                            "Glassnode 免费档无 API(需 $999/月 Professional); Santiment 为付费。\n"
                            "重启服务即可。也可直接用网页手动录入(零 Key 最准确)。Ahr999 建议照常给出(标注待确认)。")
    last_err = None
    for name, fn in sources:
        try:
            return fn()
        except Exception as e:
            last_err = name + ": " + str(e)
            log("RealizedCap 源 " + name + " 失败: " + str(e))
            continue
    return None, None, "所有 RealizedCap 源均失败: " + str(last_err)


def get_mvrv_coinglass_direct(api_key):
    """Coinglass 直出 MVRV Z-Score (若用户有 Pro Key)。返回 (value, date, raw)。"""
    url = COINGLASS_URL
    if api_key:
        url += "?api_key=" + urllib.parse.quote(api_key, safe="")
    data = fetch_json(url, timeout=HTTP_TIMEOUT, headers=UA)
    value, date = parse_mvrv(data)
    if value is None:
        if isinstance(data, dict) and data.get("error"):
            raise ValueError("Coinglass: " + str(data["error"]))
        if isinstance(data, dict) and data.get("code") not in (None, 0, "0"):
            raise ValueError("Coinglass code=" + str(data.get("code")))
        raise ValueError("Coinglass 响应无法解析")
    return value, date, data


def get_mvrv():
    """返回 (value, date, raw, error, source)。
    优先级:
       0) 手动录入 (config.json manual_mvrv) —— 零配置零 Key, 最准确
       1) 自己计算: blockchain.info 免费市值 + Keyed 已实现市值 (Glassnode/CryptoQuant)
       2) Coinglass 直出 (若有 Key)
    """
    cfg = load_config()

    # 0) 手动录入优先
    if cfg.get("manual_mvrv") is not None:
        v = float(cfg["manual_mvrv"])
        return v, "manual", {"manual": v}, None, "manual(手动录入)"

    cached = load_cache("mvrv")
    now = time.time()
    if cached and (now - cached.get("fetched_at", 0)) < MVRV_TTL and cached.get("value") is not None:
        return cached.get("value"), cached.get("date"), cached.get("raw"), None, cached.get("source")

    last_err = None

    # 1) 自己计算 (blockchain.info 免费市值 + Keyed 已实现市值)
    mc, mc_std, mcerr = get_marketcap_blockchain()
    if mc is None:
        last_err = (last_err + "; ") if last_err else ""
        last_err += "市值获取失败: " + str(mcerr)
    else:
        rc, rc_date, rc_err = get_realized_cap()
        if rc is not None:
            z = (mc - rc) / mc_std
            result = {"value": round(z, 4), "date": rc_date,
                      "raw": {"marketcap": mc, "realized_cap": rc, "std": mc_std},
                      "fetched_at": now, "source": "computed"}
            save_cache("mvrv", result)
            return result["value"], rc_date, result["raw"], None, "computed(Santiment市值+Keyed已实现市值)"
        else:
            last_err = (last_err + "; ") if last_err else ""
            last_err += "已实现市值失败: " + str(rc_err)
            if cached and cached.get("value") is not None:
                return cached.get("value"), cached.get("date"), cached.get("raw"), \
                       last_err + " (用过期缓存)", cached.get("source")

    # 3) Coinglass 直出 (若有 Key)
    if cfg.get("coinglass_api_key"):
        try:
            v, d, raw = get_mvrv_coinglass_direct(cfg["coinglass_api_key"])
            result = {"value": round(v, 4), "date": d, "raw": raw,
                      "fetched_at": now, "source": "Coinglass"}
            save_cache("mvrv", result)
            return result["value"], d, raw, None, "Coinglass"
        except Exception as e:
            last_err = (last_err + "; ") if last_err else ""
            last_err += "Coinglass: " + str(e)

    if cached and cached.get("value") is not None:
        return cached.get("value"), cached.get("date"), cached.get("raw"), \
               last_err + " (用过期缓存)", cached.get("source")
    return None, None, None, last_err or "所有 MVRV 源均失败", None

# --------------------------------------------------------------------------- #
# 建议逻辑
# --------------------------------------------------------------------------- #
def compute_advice(ahr999, mvrv):
    """
    依据用户给定的 5 档规则给出建议。
    返回 dict: level/title/action/detail/color/need_mvrv
    """
    if ahr999 is None:
        return {
            "level": "unknown",
            "title": "数据不足",
            "action": "暂无可用指标",
            "detail": "未能获取 Ahr999，无法给出建议。",
            "color": "#6b7280",
            "need_mvrv": False,
        }

    if ahr999 < AHR999_BOTTOM:
        if mvrv is None:
            return {
                "level": "undervalue_unconfirmed",
                "title": "低估区间 · 待 MVRV 确认",
                "action": "建议定投（力度待 MVRV 数据确认）",
                "detail": f"Ahr999={ahr999:.3f} < 0.45 已进入低估区间；"
                          f"MVRV Z-Score 暂缺，加倍定投或适度加投需待其数据确认。",
                "color": "#16a34a",
                "need_mvrv": True,
            }
        if mvrv < MVRV_LOW:
            return {
                "level": "severe_undervalue",
                "title": "严重低估 · 加倍定投",
                "action": "执行加倍定投",
                "detail": f"Ahr999={ahr999:.3f} < 0.45 且 MVRV Z-Score={mvrv:.2f} < 0，"
                          f"比特币价值被严重低估，建议执行加倍定投。",
                "color": "#15803d",
                "need_mvrv": False,
            }
        else:
            return {
                "level": "moderate_undervalue",
                "title": "适度低估 · 加投 / 正常投",
                "action": "适度加投或正常定投",
                "detail": f"Ahr999={ahr999:.3f} < 0.45 但 MVRV Z-Score={mvrv:.2f} ≥ 0，"
                          f"价格未达极端低估，建议适度加投或保持正常定投。",
                "color": "#65a30d",
                "need_mvrv": False,
            }

    if ahr999 <= AHR999_TOP:
        return {
            "level": "normal",
            "title": "价格正常 · 正常定投",
            "action": "执行正常定投",
            "detail": f"Ahr999={ahr999:.3f} 处于 0.45–1.2 定投区间，按计划正常定投即可。",
            "color": "#2563eb",
            "need_mvrv": False,
        }

    # ahr999 > 1.2
    if mvrv is None:
        return {
            "level": "overvalue_unconfirmed",
            "title": "偏高区间 · 待 MVRV 确认",
            "action": "建议暂停定投（是否卖出待 MVRV 确认）",
            "detail": f"Ahr999={ahr999:.3f} > 1.2 已进入偏高区间；"
                      f"MVRV Z-Score 暂缺，是否分批卖出需待其数据确认。",
            "color": "#ea580c",
            "need_mvrv": True,
        }
    if mvrv < MVRV_HIGH:
        return {
            "level": "pause_hold",
            "title": "未达极端高估 · 暂停定投持有",
            "action": "暂停定投，耐心持有",
            "detail": f"Ahr999={ahr999:.3f} > 1.2 但 MVRV Z-Score={mvrv:.2f} < 7，"
                      f"价格未达极端高估，暂停定投、耐心持有。",
            "color": "#ea580c",
            "need_mvrv": False,
        }
    else:
        return {
            "level": "severe_overvalue",
            "title": "严重高估 · 分批卖出止盈",
            "action": "开始分批卖出止盈",
            "detail": f"Ahr999={ahr999:.3f} > 1.2 且 MVRV Z-Score={mvrv:.2f} ≥ 7，"
                      f"价格严重高估，建议开始分批卖出止盈。",
            "color": "#dc2626",
            "need_mvrv": False,
        }


# --------------------------------------------------------------------------- #
# 汇总
# --------------------------------------------------------------------------- #
def build_metrics():
    beijing = datetime.datetime.utcnow() + datetime.timedelta(hours=8)
    out = {
        "updated_at": datetime.datetime.utcnow().isoformat() + "Z",
        "date_beijing": beijing.strftime("%Y-%m-%d"),
        "time_beijing": beijing.strftime("%H:%M:%S"),
    }

    btc, berr = get_binance_metrics()
    if btc:
        out.update({
            "price": btc["price"],
            "ma200": btc["ma200"],
            "trend": btc["trend"],
            "age_days": btc["age_days"],
            "ahr999": btc["ahr999"],
            "ahr999_source": btc["source"],
        })
    else:
        out["ahr999"] = None
        out["price"] = None
        out["binance_error"] = berr

    mvrv_val, mvrv_date, mvrv_raw, merr, mvrv_src = get_mvrv()
    out["mvrv_zscore"] = mvrv_val
    out["mvrv_date"] = mvrv_date
    out["mvrv_source"] = mvrv_src
    if merr:
        out["mvrv_error"] = merr
    if isinstance(mvrv_raw, (dict, list)):
        try:
            out["mvrv_raw"] = json.dumps(mvrv_raw, ensure_ascii=False)[:2000]
        except Exception:
            pass

    out["advice"] = compute_advice(out.get("ahr999"), mvrv_val)
    out["thresholds"] = {
        "ahr999_bottom": AHR999_BOTTOM,
        "ahr999_top": AHR999_TOP,
        "mvrv_low": MVRV_LOW,
        "mvrv_high": MVRV_HIGH,
    }
    return out


# --------------------------------------------------------------------------- #
# HTTP 服务
# --------------------------------------------------------------------------- #
class Handler(http.server.BaseHTTPRequestHandler):
    def _send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path, content_type):
        try:
            with open(path, "rb") as f:
                body = f.read()
        except Exception:
            self._send_json({"error": "file not found"}, 404)
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            self._send_file(os.path.join(BASE_DIR, "index.html"),
                            "text/html; charset=utf-8")
        elif path == "/api/metrics":
            try:
                self._send_json(build_metrics())
            except Exception as e:
                self._send_json({"error": str(e)}, 500)
        elif path == "/api/health":
            self._send_json({"status": "ok"})
        else:
            self._send_json({"error": "not found"}, 404)

    def do_POST(self):
        path = self.path.split("?")[0]
        if path == "/api/mvrv_manual":
            try:
                length = int(self.headers.get("Content-Length", 0) or 0)
                raw = self.rfile.read(length) if length else b"{}"
                body = json.loads(raw or b"{}")
                val = body.get("value")
                pp = os.path.join(BASE_DIR, "config.json")
                cfg = {}
                if os.path.exists(pp):
                    try:
                        cfg = json.load(open(pp, encoding="utf-8"))
                    except Exception:
                        cfg = {}
                if val is None or val == "":
                    cfg["manual_mvrv"] = None
                    out_val = None
                else:
                    out_val = float(val)
                    cfg["manual_mvrv"] = out_val
                if "_comment" not in cfg:
                    cfg["_comment"] = "MVRV 手动录入/Key 配置"
                with open(pp, "w", encoding="utf-8") as f:
                    json.dump(cfg, f, indent=2, ensure_ascii=False)
                # 清缓存，下次拉取用新值
                try:
                    os.remove(_cache_path("mvrv"))
                except Exception:
                    pass
                self._send_json({"ok": True, "value": out_val})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 400)
        else:
            self._send_json({"error": "not found"}, 404)

    def log_message(self, fmt, *args):
        log(fmt % args)


def main():
    os.makedirs(CACHE_DIR, exist_ok=True)
    try:
        server = http.server.HTTPServer(("127.0.0.1", PORT), Handler)
    except OSError as e:
        log(f"无法绑定端口 {PORT}: {e}")
        sys.exit(1)
    # 写 PID 文件，供 Start.bat 在退出时精准关闭本进程
    try:
        with open(PID_FILE, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
    except Exception:
        pass
    log(f"比特币定投指标看板已启动: http://127.0.0.1:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log("服务已停止")
    finally:
        try:
            server.shutdown()
        except Exception:
            pass
        try:
            if os.path.exists(PID_FILE):
                os.remove(PID_FILE)
        except Exception:
            pass


if __name__ == "__main__":
    main()
