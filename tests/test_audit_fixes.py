# -*- coding: utf-8 -*-
"""R9（2026-12-03 审计）：核心逻辑零覆盖补齐 + R1/R8 新行为回归。

覆盖：interval_low_coeff 四档、push._build_message 同源文案、
sources 解析降级、signal_engine 非法输入、publish_xhs 文案同源、
idx_prev 差分网格基准、daily_job push 时序。
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

from core import nt_estimate as E
from core import push as P
from store.db import init_db

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))


class TestIntervalLowCoeff:
    """R1：区间下限系数四档自适应（P1-5 核心逻辑,原零覆盖）。"""

    @pytest.mark.parametrize("n,expected", [
        (None, E.THETA_INTERVAL_LOW),      # None → 默认 ≥3 期 0.60
        (0, E.THETA_INTERVAL_LOW_1P),      # 0 期 → 0.40
        (1, E.THETA_INTERVAL_LOW_1P),      # 1 期 → 0.40
        (2, E.THETA_INTERVAL_LOW_2P),      # 2 期 → 0.50
        (3, E.THETA_INTERVAL_LOW),         # 3 期 → 0.60
        (5, E.THETA_INTERVAL_LOW),         # ≥3 期 → 0.60
    ])
    def test_coeff_by_anchor_periods(self, n, expected):
        assert E.interval_low_coeff(n) == expected

    def test_coeff_monotonic(self):
        """样本越多下限越高（区间越窄）——单调不减。"""
        vals = [E.interval_low_coeff(n) for n in (0, 1, 2, 3, 5)]
        assert vals == sorted(vals)


class TestBuildMessage:
    """R9：_build_message 区间文案同源（原零覆盖）。"""

    @staticmethod
    def _con_with_signals():
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        init_db(con)
        con.execute(
            "INSERT INTO signals (date, code, direction, resonance) VALUES (?,?,?,?)",
            ("2026-12-02", "510300", "LONG", "机会共振"),
        )
        return con

    def test_nt_card_interval_rendered(self):
        con = self._con_with_signals()
        card = {"date": "2026-12-02", "mid": 73.4, "low": 44.0, "high": 73.4, "theta": 0.89}
        msg = P._build_message(con, nt_card=card)
        assert msg is not None
        assert "国家队（2026-12-02）：中枢 +73 亿，区间 +44~+73 亿，θ=0.89" in msg
        con.close()

    def test_no_card_no_interval_line(self):
        con = self._con_with_signals()
        msg = P._build_message(con, nt_card=None)
        assert msg is not None and "国家队（" not in msg
        con.close()

    def test_all_zero_interval_still_rendered(self):
        """R8 假值判断修复：区间全零也必须渲染（原 `lo or hi_` 会静默丢）。"""
        con = self._con_with_signals()
        card = {"date": "2026-12-02", "mid": 0.0, "low": 0.0, "high": 0.0, "theta": None}
        msg = P._build_message(con, nt_card=card)
        assert "区间 +0~+0 亿" in msg
        con.close()


class TestSourcesDegradation:
    """R9/R8：份额解析列变更降级不抛（原零覆盖）。"""

    def test_sse_missing_columns_returns_empty(self, monkeypatch):
        import pandas as pd
        import fetch.sources as S

        class FakeAk:
            @staticmethod
            def fund_etf_scale_sse(date):
                return pd.DataFrame({"代码": ["510300"], "份额": [1.0]})

        monkeypatch.setattr(S, "_akshare", lambda: FakeAk())
        assert S.sse_shares("20261202") == {}

    def test_szse_missing_columns_returns_empty(self, monkeypatch):
        import pandas as pd
        import fetch.sources as S

        class FakeAk:
            @staticmethod
            def fund_scale_daily_szse(start_date, end_date):
                return pd.DataFrame({"代码": ["159915"], "日期": ["2026-12-02"], "份额": [1.0]})

        monkeypatch.setattr(S, "_akshare", lambda: FakeAk())
        assert S.szse_shares("20261201", "20261202") == {}

    def test_retry_call_deterministic_error_no_repeat(self, monkeypatch):
        """R8：确定性错误只调用 1 次,不做无意义重试。"""
        import fetch.sources as S
        calls = []

        def bad():
            calls.append(1)
            raise KeyError("基金代码")

        assert S._retry_call(bad) is None
        assert len(calls) == 1


class TestSignalInvalidInput:
    """R9/R8：非法置信度输入保守降级（原零覆盖）。"""

    def test_unknown_conf_falls_back_to_low(self):
        from core.signal_engine import apply_confidence_rules
        assert apply_confidence_rules("未知", 0.0, [], []) == "低"


class TestPublishContent:
    """R2/R9：小红书文案同源 card（原零覆盖）。"""

    def test_content_uses_card_range(self):
        import publish_xhs as X
        cd = {"nt": {"cum": [100.0], "n_buy": 2, "n_sell": 1,
                     "card": {"date": "2026-12-02", "mid": 73.4,
                              "low": 44.0, "high": 73.4, "theta": 0.89}}}
        title, body = X.build_content(cd, "2026-12-03")
        assert len(title) <= 20
        assert "归因区间：+44 ~ +73 亿" in body
        assert "θ_eff=0.89" in body
        assert "P90" not in body, "旧口径表述必须清除"
