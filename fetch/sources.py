# -*- coding: utf-8 -*-
"""数据源层：统一重试 + 优雅降级（网络失败/非交易日不抛异常到上层）。
fetch 层只做请求与解析，严禁业务逻辑。"""
from __future__ import annotations

import json
import random
import sys
import time
import urllib.request

from core.config import HTTP_RETRIES, HTTP_TIMEOUT, RETRY_BACKOFF, TENCENT_KLINE_URL


def norm_date(d) -> str | None:
    """N-7(2026-12-04 审计)：日期归一化为 ISO YYYY-MM-DD,非法返回 None。

    akshare 上游日期可能是 'YYYYMMDD' / 'YYYY-MM-DD' / date / Timestamp。
    未归一化直接 str() 会写入脏日期（'20261202' 或 '2026-12-02 00:00:00'）,
    导致与 calendar 永不匹配、MAX(date) 字符串比较跳到未来、份额静默丢失。
    """
    import datetime as _dt
    import re as _re
    if d is None:
        return None
    if isinstance(d, (_dt.datetime, _dt.date)):
        return d.strftime("%Y-%m-%d")
    s = str(d).strip()
    if not s or s.lower() in ("nan", "none", "nat"):
        return None
    s = s[:10]
    if len(s) == 8 and s.isdigit():
        s = f"{s[:4]}-{s[4:6]}-{s[6:]}"
    if not _re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return None
    try:  # 格式合法但日期非法（2026-13-45）也要拒绝
        _dt.datetime.strptime(s, "%Y-%m-%d")
    except ValueError:
        return None
    return s


def _warn(msg: str) -> None:
    """诊断可见化：akshare 源失败不再静默吞异常（CI 日志此前无任何线索）。"""
    print(f"[sources] WARNING: {msg}", file=sys.stderr, flush=True)


def _retry_call(fn, *args, **kwargs):
    """统一重试包装：网络抖动/限流时重试 HTTP_RETRIES 次,全败返回 None。
    akshare 上游（sse/szse/东财）无内置重试,单次失败即整批数据丢失
    （2026-11-20/21 CI 实测踩坑）。"""
    last_exc = None
    for attempt in range(1, HTTP_RETRIES + 1):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - 数据源异常统一降级
            last_exc = exc
            # R8(2026-12-03 审计)：确定性错误(KeyError/ValueError/TypeError)重试无意义,
            # 直接降级;仅网络/超时/IO 类异常重试,加 jitter 防多源重试风暴。
            if isinstance(exc, (KeyError, ValueError, TypeError, AttributeError)):
                break
            if attempt < HTTP_RETRIES:
                time.sleep(RETRY_BACKOFF * attempt + random.uniform(0, 0.5))
    _warn(f"{getattr(fn, '__name__', fn)} 失败: "
          f"{type(last_exc).__name__}: {str(last_exc)[:200]}")
    return None


def http_get_json(url: str, timeout: int = HTTP_TIMEOUT) -> dict | None:
    """GET + 重试退避。全败返回 None（优雅降级，不抛异常）。

    N-9(2026-12-04 审计)：与 _retry_call 对齐三件套——原实现无 jitter、
    对确定性错误也重试 3 次、失败零日志（一个标的采集失败在 CI 日志完全不可见,
    与 R8「失败不再静默吞异常」的初衷自相矛盾）。
    """

    def _fetch():
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", errors="replace"))

    last_exc = None
    for attempt in range(1, HTTP_RETRIES + 1):
        try:
            return _fetch()
        except Exception as exc:  # noqa: BLE001 - 数据源异常统一降级
            last_exc = exc
            # 确定性错误（上游返回 HTML 错误页/编码异常）重试无意义
            if isinstance(exc, (json.JSONDecodeError, UnicodeDecodeError,
                                ValueError, TypeError, AttributeError)):
                break
            if attempt < HTTP_RETRIES:
                time.sleep(RETRY_BACKOFF * attempt + random.uniform(0, 0.5))
    _warn(f"http_get_json 失败: {type(last_exc).__name__}: {str(last_exc)[:200]}")
    return None


# ----------------------------------------------------------------
# 腾讯 K 线（ETF 与指数共用）
# ----------------------------------------------------------------
TENCENT_KLINE_RANGE_URL = ("https://web.ifzq.gtimg.cn/appstock/app/fqkline/"
                           "get?param={symbol},day,{start},{end},{count},qfq")


def _parse_kline_rows(rows: list) -> list[tuple]:
    out = []
    for r in rows:
        try:
            date = r[0]
            o, c, h, low = float(r[1]), float(r[2]), float(r[3]), float(r[4])
            vol = float(r[5])
            # L13 终审修(2026-12-04)：美股区间行的第 7 列可能是结构化 dict
            # （分红/复权元数据,如 {'FHcontent':..., 'cqr':...}）,float(dict) 抛 TypeError
            # 会穿透 backfill_klines → daily_job 崩溃。非标量一律视作 amount 缺失。
            raw_amount = r[6] if len(r) > 6 else None
            if isinstance(raw_amount, (dict, list)) or raw_amount in ("", None):
                amount = None
            else:
                amount = float(raw_amount)
            # amount 缺失即 None（消费方 _market_amount 已容忍 null）;
            # 不做均价×量估算——估算值无标记静默入库,违反口径诚实纪律
            out.append((date, o, c, h, low, vol, amount))
        except (ValueError, IndexError, TypeError):
            continue
    return out


def tencent_kline(symbol: str, count: int) -> list[tuple[str, float, float, float, float, float, float]]:
    """近 count 日 K 线（单次请求,腾讯单次上限约 641 条）。失败返回 []。"""
    data = http_get_json(TENCENT_KLINE_URL.format(symbol=symbol, count=count))
    if not data:
        return []
    node = (data.get("data") or {}).get(symbol) or {}
    rows = node.get("qfqday") or node.get("day") or []
    return _parse_kline_rows(rows)


def tencent_kline_full(symbol: str, start: str, end: str) -> list[tuple[str, float, float, float, float, float, float]]:
    """区间全量 K 线（分页拉取,学 A-Resonance KLINE_URL_RANGE 模式）。
    start/end: 'YYYY-MM-DD'。从 end 往前按 600 天窗口翻页直到覆盖 start。"""
    from datetime import datetime, timedelta
    all_rows: dict[str, tuple] = {}
    end_d = datetime.strptime(end, "%Y-%m-%d")
    start_d = datetime.strptime(start, "%Y-%m-%d")
    cur_end = end_d
    for _ in range(20):  # 最多 20 页保险
        cur_start = cur_end - timedelta(days=620)
        seg_start = max(cur_start, start_d).strftime("%Y-%m-%d")
        url = TENCENT_KLINE_RANGE_URL.format(symbol=symbol, start=seg_start,
                                             end=cur_end.strftime("%Y-%m-%d"), count=620)
        data = http_get_json(url)
        if not data:
            break
        node = (data.get("data") or {}).get(symbol) or {}
        rows = node.get("qfqday") or node.get("day") or []
        if not rows:
            break
        for row in _parse_kline_rows(rows):
            all_rows[row[0]] = row
        first_date = rows[0][0]
        if first_date <= start:
            break
        cur_end = datetime.strptime(first_date, "%Y-%m-%d") - timedelta(days=1)
        if cur_end < start_d:
            break
    return [all_rows[d] for d in sorted(all_rows)]


# ----------------------------------------------------------------
# akshare 份额（导入延迟,失败降级为空）
# ----------------------------------------------------------------
def _akshare():
    import akshare as ak
    return ak


def sse_shares(date: str) -> dict[str, float]:
    """上交所某交易日全部 ETF 份额。date: 'YYYYMMDD'。返回 {code: shares(份)}。失败返回 {}。"""
    df = _retry_call(lambda d: _akshare().fund_etf_scale_sse(date=d), date)
    if df is None or df.empty:
        if df is not None:
            _warn(f"sse_shares({date}) 返回空 DataFrame")
        return {}
    # R8(2026-12-03 审计)：上游改列名时 `_retry_call` 之外的解析循环会抛 KeyError
    # 击穿整条链。加列存在性校验,缺失即降级 {} + 告警,不中断采集。
    if not {"基金代码", "基金份额"}.issubset(df.columns):
        _warn(f"sse_shares({date}) 上游列变更: {list(df.columns)[:8]}")
        return {}
    out = {}
    for _, row in df.iterrows():
        try:
            code = str(row["基金代码"]).zfill(6)
            out[code] = float(row["基金份额"])
        except (TypeError, ValueError):
            continue
    return out


def szse_shares(start: str, end: str) -> dict[str, dict[str, float]]:
    """深交所区间份额。start/end: 'YYYYMMDD'。返回 {code: {date: shares}}。失败返回 {}。"""
    df = _retry_call(lambda s, e: _akshare().fund_scale_daily_szse(start_date=s, end_date=e), start, end)
    if df is None or df.empty:
        if df is not None:
            _warn(f"szse_shares({start}-{end}) 返回空 DataFrame")
        return {}
    # R8(2026-12-03 审计)：同 sse_shares,列缺失降级不抛。
    if not {"基金代码", "日期", "基金份额"}.issubset(df.columns):
        _warn(f"szse_shares({start}-{end}) 上游列变更: {list(df.columns)[:8]}")
        return {}
    out: dict[str, dict[str, float]] = {}
    bad_dates = 0
    for _, row in df.iterrows():
        try:
            code = str(row["基金代码"]).zfill(6)
            d = norm_date(row["日期"])
            if not d:
                bad_dates += 1
                continue
            out.setdefault(code, {})[d] = float(row["基金份额"])
        except (TypeError, ValueError):
            continue
    if bad_dates:
        _warn(f"szse_shares({start}-{end}) 跳过 {bad_dates} 行非法日期")
    return out


# 注：原「降级链执行器 run_chain」（学 etf-tracker source_chain）从未接线,
# 已删除（AUDIT-REPORT A6）。多源降级需求出现时按 http_get_json 重试模式新建。
