# -*- coding: utf-8 -*-
"""invalid_delta 读侧过滤补漏回归（增量审计 2026-11-17 发现）：
backtest.event_window_path / run_event_study 合计口径、
calibration.total_shares_at / calibrated_daily_flow 原先读裸 shares
未过滤折算/噪声日——跨折算日的事件窗口会出现机械跳变。
"""
from __future__ import annotations

import sqlite3

import pytest


@pytest.fixture()
def con():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE etf_daily (code TEXT, date TEXT, close REAL, shares REAL, PRIMARY KEY(code, date));
        CREATE TABLE invalid_delta (code TEXT, date TEXT, reason TEXT, PRIMARY KEY(code, date));
        CREATE TABLE events (name TEXT, event_date TEXT, etype TEXT, note TEXT);
        CREATE TABLE fund_holders (code TEXT, report_date TEXT, entity TEXT, shares_yi REAL);
    """)
    # 5 日连续份额 100→101→(折算日 202)→103→104,价格恒定
    # 折算日若未剔除,shares_indexed 会出现 ~+100% 机械跳变
    days = ["2024-09-16", "2024-09-17", "2024-09-18", "2024-09-19", "2024-09-20", "2024-09-23", "2024-09-24"]
    shares = [100.0, 101.0, 202.0, 103.0, 104.0, 105.0, 106.0]
    for d, s in zip(days, shares):
        conn.execute("INSERT INTO etf_daily VALUES ('510310', ?, 2.0, ?)", (d, s * 1e8))
    conn.execute("INSERT INTO invalid_delta VALUES ('510310', '2024-09-18', '折算日,无申赎含义')")
    conn.commit()
    yield conn
    conn.close()


class TestEventWindowPathFiltersInvalidDelta:
    def test_split_day_excluded_from_path(self, con):
        from core.backtest import event_window_path
        out = event_window_path(con, "2024-09-20", "510310", pre=2, post=2)
        assert "error" not in out
        # 折算日 09-18 必须不在路径中
        assert "2024-09-18" not in out["dates"]
        # 剔除后序列单调递增,无机械跳变
        idx = out["shares_indexed"]
        assert idx == sorted(idx), f"路径仍含机械跳变: {idx}"


class TestTotalSharesAtSkipsInvalidDelta:
    def test_anchor_day_is_split_returns_prior_day(self, con):
        from core.calibration import total_shares_at
        # 询问折算日当日 → 应回退到前一有效日 101,而不是 202
        assert total_shares_at(con, "510310", "2024-09-18") == pytest.approx(101.0)

    def test_normal_day_returns_same_day(self, con):
        from core.calibration import total_shares_at
        assert total_shares_at(con, "510310", "2024-09-20") == pytest.approx(104.0)

    def test_prior_day_valid_returns_its_shares(self, con):
        """N-20a(2026-12-04 审计)：原测试名说「返回 None」实际断言 101.0,
        名实矛盾且从未构造「全部前置日无效」场景。拆成两个测试。"""
        from core.calibration import total_shares_at
        assert total_shares_at(con, "510310", "2024-09-17") == pytest.approx(101.0)

    def test_all_prior_invalid_returns_none(self, con):
        """真覆盖「所有前置日均无效」→ 返回 None。"""
        from core.calibration import total_shares_at
        # 把 09-16 与 09-17 都标记为无效 → 09-18 之前无有效日
        con.execute("INSERT OR REPLACE INTO invalid_delta VALUES ('510310','2024-09-16','披露噪声')")
        con.execute("INSERT OR REPLACE INTO invalid_delta VALUES ('510310','2024-09-17','披露噪声')")
        con.commit()
        assert total_shares_at(con, "510310", "2024-09-18") is None


class TestCalibratedDailyFlowSkipsInvalidDelta:
    def test_latest_delta_uses_valid_rows(self, con):
        """N-20b(2026-12-04 审计)：原断言 `nt_flow_yi is None` 与被测逻辑无关
        （无 fund_holders 时函数 early-return,走不到 rows 查询),
        即使删掉 invalid_delta 过滤该测试也照样通过。补锚点后断言真实 Δ 值。
        """
        from core.calibration import calibrated_daily_flow
        # 补两条锚点构造有效 θ。两期须落在「无折算」的区间内,且 Δ份额 >=0.5 亿,
        # 否则 estimate_theta 判 valid=False（θ=None → 函数 early-return）。
        # 09-19(103) 与 09-20(104):Δ=+1 亿份,Δ持仓=+1 亿 → θ=1.0
        con.execute("INSERT INTO fund_holders VALUES ('510310','2024-09-19','中央汇金投资',100.0)")
        con.execute("INSERT INTO fund_holders VALUES ('510310','2024-09-20','中央汇金投资',101.0)")
        con.commit()
        # 问 09-19:最近两行 09-18(折算 202)与 09-17(101)
        # 过滤后应取 09-19(103) vs 09-17(101),Δ=+2 亿份,而非 +101 亿份;
        # total_flow_yi = Δ份额 × close = 2 × 2.0 = 4.0 亿
        out = calibrated_daily_flow(con, "510310", "2024-09-19")
        assert out["total_flow_yi"] == pytest.approx(4.0), (
            f"跨折算日差分应过滤为 Δ+2 亿份(×close 2.0 = 4.0 亿),实际 {out}")
        # 变异守护:若删掉 invalid_delta 过滤,Δ 会变成 103-202=-99 亿份 → total_flow=-198
        assert out["total_flow_yi"] > 0
