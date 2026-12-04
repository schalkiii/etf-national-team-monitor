# -*- coding: utf-8 -*-
"""融资余额采集（复用 A-Resonance 验证过的方案：akshare stock_margin_sse 区间接口）。
学 A-Resonance：东财合并源 + SSE 区间源,失败优雅降级返回空。"""
from __future__ import annotations

import sqlite3

from fetch.sources import _retry_call, _warn, norm_date
from store.db import log_fetch


def _norm_date(d) -> str | None:
    """N-7：统一走 sources.norm_date（单一真相,保留旧名供既有调用方兼容）。"""
    return norm_date(d)


def fetch_margin_sse(start: str, end: str) -> list[dict]:
    """上交所融资余额区间。start/end: 'YYYYMMDD'。返回 [{date, fin_balance_yi, loan_balance_yi}]。"""
    df = _retry_call(
        lambda s, e: __import__("akshare").stock_margin_sse(start_date=s, end_date=e), start, end
    )
    # N-6(2026-12-04 审计)：列校验必须覆盖 row[...] 直接访问的列。
    # 原实现只校验「融资余额」,row["信用交易日期"] 抛 KeyError 会冒泡到
    # backfill_margin → daily_incremental → daily_job,整条日更链崩溃。
    required = {"信用交易日期", "融资余额"}
    if df is None or df.empty or not required.issubset(df.columns):
        if df is not None:
            _warn(f"fetch_margin_sse({start}-{end}) 列缺失或为空: "
                  f"{list(df.columns)[:8] if not df.empty else 'empty'}")
        return []
    rows = []
    for _, row in df.iterrows():
        date = norm_date(row["信用交易日期"])
        if not date:
            continue
        try:
            fin = float(row.get("融资余额"))
        except (TypeError, ValueError):
            continue
        # akshare stock_margin_sse 融资余额单位为「元」,统一换算为「亿」入库
        if fin > 1e9:  # >10亿说明原始单位是元（万亿级数据 1e12）
            fin /= 1e8
        try:
            loan = float(row.get("融券余量金额"))
        except (TypeError, ValueError):
            loan = None
        else:
            if loan and loan > 1e9:
                loan /= 1e8
        rows.append({"date": date, "fin_balance_yi": fin, "loan_balance_yi": loan, "source": "sse"})
    return sorted(rows, key=lambda r: r["date"])


def fetch_margin_szse(date_q: str) -> list[dict]:
    """深交所某月融资余额（akshare stock_margin_szse 按月查询）。

    2026-11-17 实测接口返回空（失效或已变更），已从 backfill_margin 移除调用。
    保留函数供接口恢复后重新接入：恢复时在 backfill_margin 尾部补逐月循环即可。
    """
    try:
        import akshare as ak
        df = ak.stock_margin_szse(date=date_q)
        if df is None or df.empty:
            return []
        rows = []
        for _, row in df.iterrows():
            date = _norm_date(str(row.get("日期") or row.get("信用交易日期") or ""))
            if not date:
                continue
            try:
                fin = float(row.get("融资余额"))
            except (TypeError, ValueError):
                continue
            if fin > 1e9:  # 元 → 亿
                fin /= 1e8
            rows.append({"date": date, "fin_balance_yi": fin, "loan_balance_yi": None, "source": "szse"})
        return rows
    except Exception:
        return []


def upsert_margin(con: sqlite3.Connection, rows: list[dict]) -> int:
    # R6(2026-12-03 审计)：写库集中到 store 层。
    from store.db import upsert_margin_row
    n = 0
    for r in rows:
        upsert_margin_row(con, r["date"], r["fin_balance_yi"], r["loan_balance_yi"], r["source"])
        n += 1
    con.commit()
    return n


def backfill_margin(con: sqlite3.Connection, months: int = 36) -> int:
    """回填近 N 个月融资余额（沪市区间接口;深市接口 2026-11 实测失效,单边口径）。

    沪市融资余额占两市大头（~55%），其 5 日变化率与两市口径高度同步，
    L5 灯与图 4 以「沪市」单边口径运行——幅度近似可用,绝对值有偏。
    """
    from datetime import datetime, timedelta
    end_d = datetime.now()
    start_d = end_d - timedelta(days=30 * months)
    total = 0
    rows = fetch_margin_sse(start_d.strftime("%Y%m%d"), end_d.strftime("%Y%m%d"))
    if rows:
        total += upsert_margin(con, rows)
    log_fetch(con, "akshare", "backfill_margin_sse_only", total > 0, total)
    return total
