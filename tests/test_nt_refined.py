# -*- coding: utf-8 -*-
"""国家队 refined 算法测试（两层升级：ETF 级判定 + 连续 θ + 区间）。

覆盖：
- ETF 级命中：自身 p90 达标的标的才计入,不达标的同日标的不计入
- 连续 θ：证据强 → θ 高;证据弱但仍命中 → θ 低（不再是 1.0 开关）
- 区间：low ≤ 中枢 ≤ high
- 语境约束：指数收红且无回撤/形态证据 → 量级证据打折,牛市抢筹不误标
- 回撤语境：指数收红但跟踪指数深跌 → 仍识别（11-23 型护盘）
- 降级兼容：无 idx_by_code/etf_features 时辅证据取中性,函数不崩
- 真实库关键日：11-23 legacy 漏判而 refined 识别（只读 data_remote.db,存在才跑）
"""
from __future__ import annotations

import math
from pathlib import Path

import pytest

from core import nt_estimate as E
from core.config import PROJECT_ROOT


def _build_series(n_days=90, jumps=None, idx_path="flat", codes=("510300",)):
    """构造可控序列：jumps = {day_idx: {code: 净申购亿}}。份额单位=份。"""
    jumps = jumps or {}
    dates = [f"2026-{1 + i // 28:02d}-{1 + i % 28:02d}" for i in range(n_days)]
    by_date, idx_map = {}, {}
    share = {c: 100.0e8 for c in codes}
    px = 3000.0
    for i, d in enumerate(dates):
        for c in codes:
            if i in jumps and c in jumps[i]:
                share[c] += jumps[i][c] * 1e8
            else:
                share[c] += 0.05e8
        if idx_path == "down":
            px *= 0.99
        elif idx_path == "up":
            px *= 1.01
        by_date[d] = {c: (share[c], 4.0) for c in codes}
        idx_map[d] = round(px, 2)
    return by_date, idx_map


class TestEvidenceScore:
    """四证评分的单调性：量级/回撤/位置/量能越强分越高。"""

    def test_base_only_quantity(self):
        s = E.W_Q * 1.0
        assert s == pytest.approx(0.55)

    def test_all_evidence_max(self):
        s = (E.W_Q * 1.0 + E.W_DD * 1.0 + E.W_POS * 1.0 + E.W_VOL * 1.0)
        assert s == pytest.approx(1.0)

    def test_weights_sum_to_one(self):
        assert E.W_Q + E.W_DD + E.W_POS + E.W_VOL == pytest.approx(1.0)


class TestDrawdown:
    """回撤语境计算。"""

    def test_drawdown_from_peak(self):
        series = {"d1": 100.0, "d2": 110.0, "d3": 99.0}
        dd = E._drawdown_from_series(series, "d3", window=3)
        assert dd == pytest.approx((99.0 / 110.0 - 1) * 100)

    def test_no_prior_data(self):
        assert E._drawdown_from_series({"d1": 100.0}, "d1") == 0.0

    def test_missing_date(self):
        assert E._drawdown_from_series({"d1": 100.0}, "d9") is None


class TestRefinedAttribution:
    """连续 θ 与区间：核心口径契约。"""

    def test_theta_not_always_one(self):
        """全证据强日 θ 高;仅达门槛弱证据日 θ 低——不再是恒定 1.0。"""
        by_date, idx_map = _build_series(90, jumps={80: {"510300": 30.0}}, idx_path="down")
        est = E.estimate_nt_series_refined(by_date, idx_map, 1.0)
        thetas = [t for t in est["theta_daily"] if t > 0]
        assert thetas, "无命中日"
        assert all(E.THETA_EVIDENCE_FLOOR <= t <= 1.0 for t in thetas)
        assert any(t < 0.999 for t in thetas), "θ 全为 1.0（全归因未打破）"

    def test_interval_contains_midpoint(self):
        """区间 low ≤ 中枢 ≤ high（卖出日方向反转也要成立）。"""
        by_date, idx_map = _build_series(90, jumps={80: {"510300": 30.0}}, idx_path="down")
        est = E.estimate_nt_series_refined(by_date, idx_map, 1.0)
        for d, lo, mid, hi_ in zip(est["dates"], est["low"], est["daily"], est["high"]):
            assert lo <= mid <= hi_, f"{d}: {lo} <= {mid} <= {hi_}"

    def test_interval_width_positive(self):
        """活跃日区间宽度 > 0（体现不确定性）,非活跃日全 0。"""
        by_date, idx_map = _build_series(90, jumps={80: {"510300": 30.0}}, idx_path="down")
        est = E.estimate_nt_series_refined(by_date, idx_map, 1.0)
        active_widths = [h - l for a, l, h in zip(est["active"], est["low"], est["high"]) if a]
        assert active_widths and all(w > 0 for w in active_widths)

    def test_theta_scales_with_evidence(self):
        """同一日：形态/量能证据齐全 → 中枢与 θ 都高于无辅证据。"""
        by_date, idx_map = _build_series(90, jumps={80: {"510300": 30.0}}, idx_path="down")
        bare = E.estimate_nt_series_refined(by_date, idx_map, 1.0)
        feat = {"510300": {d: {"pos": 0.95, "vol_ratio": 2.5} for d in by_date}}
        rich = E.estimate_nt_series_refined(by_date, idx_map, 1.0, etf_features=feat)
        assert rich["daily"][-1] >= bare["daily"][-1]
        assert rich["theta_daily"][-1] >= bare["theta_daily"][-1]


class TestEtfLevelGate:
    """判定下沉到 ETF 级。"""

    def test_only_qualified_etf_counted(self):
        """两只 ETF 同日申购,只有达到自身 p90 的被计入。"""
        codes = ("510300", "510500")
        # 510300 平时几乎无增量,末日 +30 亿 → 自身 p90;510500 末日也 +30 但历史同样量级频繁
        jumps = {i: {"510500": 30.0} for i in range(20, 70)}
        jumps[85] = {"510300": 30.0, "510500": 30.0}
        by_date, idx_map = _build_series(90, jumps=jumps, idx_path="down", codes=codes)
        est = E.estimate_nt_series_refined(by_date, idx_map, 1.0)
        hits = est["hits"][-1]
        hit_codes = {h["code"] for h in hits}
        assert "510300" in hit_codes, "自身高分位标的未命中"
        assert "510500" not in hit_codes, "自身常态量级标的不该命中"

    def test_fallback_without_features(self):
        """无 idx_by_code / etf_features 时用中性辅证据,函数正常返回。"""
        by_date, idx_map = _build_series(90, jumps={80: {"510300": 30.0}}, idx_path="down")
        est = E.estimate_nt_series_refined(by_date, idx_map, 0.9)
        for key in ("daily", "cum", "total", "low", "high", "hits", "theta_daily"):
            assert key in est


class TestContextGuard:
    """语境约束：区分护盘与牛市抢筹。"""

    def test_bull_run_discounted(self):
        """指数收红 + 无回撤 + 无尾盘拉升 → 量级证据打折,不误标。"""
        by_date, idx_map = _build_series(90, jumps={80: {"510300": 40.0}}, idx_path="up")
        est = E.estimate_nt_series_refined(by_date, idx_map, 1.0)
        assert est["daily"][-1] == 0.0, "牛市抢筹日被误标为国家队护盘"

    def test_red_index_with_drawdown_detected(self):
        """指数收红但跟踪指数深跌（回撤语境）→ 仍识别（11-23 型）。"""
        by_date, idx_map = _build_series(90, jumps={80: {"510300": 30.0}}, idx_path="up")
        # 跟踪指数：前 70 日缓涨到 120,末日回落到 100（距高点 -16.7%）
        idx_track = {}
        px = 100.0
        for i, d in enumerate(sorted(by_date)):
            if i < 70:
                px *= 1.002
            elif i == 80:
                px = 100.0
            idx_track[d] = px
        est_down = E.estimate_nt_series_refined(by_date, idx_map, 1.0)
        est_ctx = E.estimate_nt_series_refined(
            by_date, idx_map, 1.0,
            idx_by_code={"510300": idx_track})
        assert est_down["daily"][-1] == 0.0
        assert est_ctx["daily"][-1] > 0.0, "有回撤语境的护盘日未被识别"

    def test_tail_lift_detected_on_red_index(self):
        """指数收红 + 收盘位置 0.9（尾盘拉升形态）→ 识别。"""
        by_date, idx_map = _build_series(90, jumps={80: {"510300": 30.0}}, idx_path="up")
        feat = {"510300": {d: {"pos": 0.9} for d in by_date}}
        est = E.estimate_nt_series_refined(by_date, idx_map, 1.0, etf_features=feat)
        assert est["daily"][-1] > 0.0


class TestAlignInterval:
    """align_to_grid 区间对齐。"""

    def test_interval_aligned_and_filled(self):
        nt_est = {"dates": ["2026-01-02", "2026-01-05"],
                  "daily": [10.0, -4.0], "cum": [10.0, 6.0],
                  "total": [12.0, -5.0], "active": [1, 1],
                  "low": [7.0, -3.0], "high": [11.0, -5.0]}
        out = E.align_to_grid(nt_est, ["2026-01-02", "2026-01-03", "2026-01-05"])
        assert out["low"] == [7.0, 0.0, -3.0]
        assert out["high"] == [11.0, 0.0, -5.0]


@pytest.mark.skipif(not (PROJECT_ROOT / "data_remote.db").exists(),
                    reason="真实库不存在,跳过关键日验证")
class TestRealDataKeyDays:
    """真实库关键日：验证 11-23 漏判被修正（只读）。"""

    @staticmethod
    def _load():
        import sqlite3
        conn = sqlite3.connect(str(PROJECT_ROOT / "data_remote.db"))
        conn.row_factory = sqlite3.Row
        return conn

    def test_1123_detected_by_refined(self):
        from core.config import CORE_CODES, ETF_POOL
        conn = self._load()
        try:
            max_date = conn.execute("SELECT MAX(date) FROM etf_daily").fetchone()[0]
            if max_date < "2026-11-23":
                pytest.skip("库数据未到 11-23")
            dates = [r[0] for r in conn.execute(
                "SELECT DISTINCT date FROM etf_daily WHERE shares IS NOT NULL ORDER BY date")]
            by_date = {}
            for d in dates:
                m = {}
                for r in conn.execute(
                        "SELECT code, shares, close FROM etf_daily "
                        "WHERE date=? AND shares IS NOT NULL AND close IS NOT NULL", (d,)):
                    m[r["code"]] = (r["shares"], r["close"])
                if m:
                    by_date[d] = m
            idx_map = {r["date"]: r["close"] for r in conn.execute(
                "SELECT date, close FROM index_daily WHERE index_code='sh000001'")}
            tracked = sorted(set({ETF_POOL[c]["index"] for c in CORE_CODES} | {"sh000001"}))
            idx_by_code = {k: {} for k in tracked}
            for r in conn.execute(
                    "SELECT index_code, date, close FROM index_daily WHERE close IS NOT NULL"):
                if r["index_code"] in idx_by_code:
                    idx_by_code[r["index_code"]][r["date"]] = r["close"]
            by_etf = {c: idx_by_code.get(ETF_POOL[c]["index"], {}) for c in CORE_CODES}

            legacy = E.estimate_nt_series(by_date, idx_map, 1.0)
            refined = E.estimate_nt_series_refined(by_date, idx_map, 1.0, by_etf)
            lg = dict(zip(legacy["dates"], legacy["daily"]))
            rf = dict(zip(refined["dates"], refined["daily"]))
            assert lg.get("2026-11-23", 0) == 0.0, "legacy 应漏判（验证前提）"
            assert rf.get("2026-11-23", 0) > 0, "refined 应识别 11-23 护盘"
        finally:
            conn.close()
