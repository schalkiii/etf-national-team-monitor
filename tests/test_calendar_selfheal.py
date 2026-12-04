# -*- coding: utf-8 -*-
"""daily_incremental 日历自愈回归（2026-11-17 踩坑）：
calendar 停在旧日期时，daily_incremental 必须先自愈日历再采沪市份额，
否则 trading_days 返回空 → 沪市份额静默停采。"""
from __future__ import annotations

import sqlite3
from unittest.mock import patch

from fetch.collector import daily_incremental


def _mk_con():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    return con


class TestDailyIncrementalCalendarSelfHeal:
    def test_stale_calendar_self_heals(self):
        """N-20c(2026-12-04 审计)：必须验证「自愈后份额真的采到」。

        原实现把 rebuild_calendar mock 成 no-op + sse_shares mock 成 {},
        唯一断言是「rebuild_calendar 被调用过」——但日历从未被修复、
        trading_days 必然为空、份额必然采不到,测试对原 bug 零守护。
        现改为：让 rebuild_calendar 真实执行（从库内 index_daily 补齐）,
        并断言沪市份额确实入库。
        """
        import sys
        sys.path.insert(0, "tests")
        from store.db import init_db
        import conftest

        con = _mk_con()
        init_db(con)
        conftest.seed(con)

        # 先种入 seed 同窗的日历行,再砍到旧日期模拟停跑
        days = [r["date"] for r in con.execute(
            "SELECT DISTINCT date FROM etf_daily ORDER BY date")]
        for d in days:
            con.execute("INSERT OR REPLACE INTO calendar (date, is_trading) VALUES (?,1)", (d,))
        con.execute("DELETE FROM calendar WHERE date > '2026-06-10'")
        con.commit()
        stale_max = con.execute("SELECT MAX(date) FROM calendar").fetchone()[0]
        assert stale_max <= "2026-06-10"

        # 只 mock 网络源,让 rebuild_calendar 真实执行。
        # 同时 patch datetime.now() 到种子窗口内（种子止于 2026-10,而 daily_incremental
        # 用 datetime.now() 算窗口——不 patch 则窗口落在未来,trading_days 必然为空,
        # 测的是时间错位而非日历自愈）。
        import datetime as _dt

        class _FakeDT(_dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 10, 9, 16, 0)

        with patch("fetch.collector.backfill_klines", return_value=0), \
             patch("fetch.collector.sse_shares", return_value={"510300": 1.5e10}), \
             patch("fetch.collector.szse_shares", return_value={}), \
             patch("fetch.margin.backfill_margin", return_value=0), \
             patch("core.splits.repair_existing", return_value={}), \
             patch("fetch.collector.datetime", _FakeDT):
            inc = daily_incremental(con, days=5)

        # 日历必须被真实修复（从 index_daily 补齐）
        new_max = con.execute("SELECT MAX(date) FROM calendar").fetchone()[0]
        assert new_max > stale_max, f"日历未自愈: 仍停在 {new_max}"
        # 关键:自愈后 trading_days 非空 → 沪市份额真的采到了
        assert inc["share_rows"] > 0, (
            f"日历自愈后沪市份额必须采到（原 bug:trading_days 空 → 静默停采）,实际 {inc}")


class TestCalendarHistoryPreserved:
    """P1-1 回归：daily 增量自愈不得删除历史日历（400 日热力图窗口依赖）。"""

    def test_rebuild_calendar_keeps_old_dates(self):
        import sys
        sys.path.insert(0, "tests")
        import conftest
        from store.db import init_db
        from fetch.calendar import rebuild_calendar

        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        init_db(con)
        conftest.seed(con)
        # 种子窗口 2026-06 ~ 10,再模拟库内已有更早一年的日历
        old_date = "2024-01-02"
        con.execute("INSERT OR IGNORE INTO calendar VALUES (?,1)", (old_date,))
        con.commit()
        assert con.execute("SELECT COUNT(*) FROM calendar WHERE date=?", (old_date,)).fetchone()[0] == 1

        rebuild_calendar(con, lookback_days=120)
        assert con.execute("SELECT COUNT(*) FROM calendar WHERE date=?", (old_date,)).fetchone()[0] == 1, (
            "rebuild_calendar 不应 DELETE 历史日历")
        con.close()
