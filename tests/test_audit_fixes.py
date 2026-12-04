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
sys.path.insert(0, str(Path(__file__).resolve().parent))  # 同目录测试模块互导

from test_nt_refined import _build_series  # noqa: E402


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


class TestInvalidDeltaReasonSemantics:
    """H1（2026-12-04 审计）：折算日次日差分有效,噪声日次日差分丢弃。

    原实现整行剔除 invalid_delta,导致该标的次日也因 `code in prev_map` 失败
    而连带丢失——每有一个折算/噪声日就少算 2 天流量。
    """

    @staticmethod
    def _series():
        """5 日序列：100 → 101 → 202(折算/噪声标记日) → 103 → 104(亿份)。"""
        dates = [f"2026-01-0{i}" for i in range(1, 6)]
        shares = [100.0, 101.0, 202.0, 103.0, 104.0]
        by_date = {d: {"510300": (sh * 1e8, 1.0)} for d, sh in zip(dates, shares)}
        return dates, by_date

    def test_split_day_next_diff_kept(self):
        """折算日次日（103-202=-99 是折算口径变化）……用真实场景：折算后口径连续。"""
        dates, by_date = self._series()
        # 折算日 202→次日 103：折算后真实口径下应视为 103 与 202 不可比,
        # 但 H1 的语义是「折算日可作基准」→ 这里用能体现差异的构造:
        # 折算日前后同为折算后口径时,次日差分有效。
        by_date[dates[2]] = {"510300": (102.0e8, 1.0)}  # 折算日份额(折算后口径)
        by_date[dates[3]] = {"510300": (103.0e8, 1.0)}
        invalid = {(("510300"), dates[2]): "折算日,无申赎含义"}
        est = E.estimate_nt_series_refined(by_date, {d: 3000.0 for d in dates}, 1.0,
                                           invalid_reasons=invalid)
        di = {d: i for i, d in enumerate(est["dates"])}
        # 次日(01-04)差分 = 103-102 = +1 亿,应保留
        assert dates[3] in di, "折算日次日不应被连带丢弃"
        assert est["total"][di[dates[3]]] == pytest.approx(1.0), (
            f"折算日次日差分应有效(+1 亿),实际 {est['total'][di[dates[3]]]}")
        # 折算日当天差分必须丢弃
        assert dates[2] not in di or est["total"][di[dates[2]]] == 0.0

    def test_noise_day_next_diff_dropped(self):
        """噪声日次日差分必须丢弃（基准值不可信）。"""
        dates, by_date = self._series()
        invalid = {(("510300"), dates[2]): "披露噪声,次日反向回归"}
        est = E.estimate_nt_series_refined(by_date, {d: 3000.0 for d in dates}, 1.0,
                                           invalid_reasons=invalid)
        di = {d: i for i, d in enumerate(est["dates"])}
        assert dates[3] not in di, "噪声日次日差分必须丢弃"
        assert dates[2] not in di, "噪声日当天差分必须丢弃"

    def test_no_invalid_reasons_keeps_all(self):
        """未传 invalid_reasons 时行为不变（向后兼容）。"""
        dates, by_date = self._series()
        est = E.estimate_nt_series_refined(by_date, {d: 3000.0 for d in dates}, 1.0)
        assert len(est["dates"]) == 4, "无标记时应有 4 条差分"


class TestP90UnavailableNoHit:
    """H2（2026-12-04 审计）：p90 不可估时该标的不得参与命中。

    原实现 q_evidence 取常数 0.5,恰好使 score = 0.55×0.5 + 0.20×1.0 + 0.15×0.5
    = 0.55 = REFINED_HIT_SCORE,`<` 比较不成立 → 0.01 亿申购被按 θ=0.753 归因。
    """

    def test_short_history_tiny_flow_not_counted(self):
        by_date, idx_map = _build_series(40, jumps={38: {"510300": 0.01}}, idx_path="down")
        est = E.estimate_nt_series_refined(by_date, idx_map, 1.0)
        assert est["daily"][-1] == 0.0, "样本<60日(p90 不可估)时微小申购不得命中"
        assert est["hits"][-1] == []

    def test_short_history_large_flow_not_counted(self):
        """样本不足时大额申购同样不命中（量级证据缺失,无法判断是否达 p90）。"""
        by_date, idx_map = _build_series(40, jumps={38: {"510300": 100.0}}, idx_path="down")
        est = E.estimate_nt_series_refined(by_date, idx_map, 1.0)
        assert est["daily"][-1] == 0.0, "样本不足时不得凭回撤语境命中"

    def test_sufficient_history_still_hits(self):
        """样本充足(≥60日)时行为不变。"""
        by_date, idx_map = _build_series(90, jumps={88: {"510300": 100.0}}, idx_path="down")
        est = E.estimate_nt_series_refined(by_date, idx_map, 1.0)
        assert est["daily"][-1] > 0.0, "样本充足时深跌日大额申购应命中"


class TestHeadlineInvalidDeltaFilter:
    """H3（2026-12-04 审计）：头条 5 日变化必须过滤 invalid_delta。"""

    def test_split_day_not_inflating_headline(self):
        import sqlite3 as _sq
        from store.db import init_db as _init
        from core.analysis import combined_core_description
        from core.config import CORE_CODES
        con = _sq.connect(":memory:"); con.row_factory = _sq.Row; _init(con)
        # invalid_delta 由 core/splits.py 建,init_db 不含,测试需自建
        con.execute("CREATE TABLE invalid_delta (code TEXT NOT NULL, date TEXT NOT NULL,"
                    " reason TEXT NOT NULL, PRIMARY KEY (code, date))")
        dates = [f"2026-01-{i:02d}" for i in range(1, 8)]
        code = CORE_CODES[0]
        for i, d in enumerate(dates):
            # 第 4 日份额翻倍（模拟折算）,其余日缓慢增长
            shares = 100e8 if i < 3 else 200e8
            con.execute("INSERT INTO etf_daily (code,date,shares) VALUES (?,?,?)",
                        (code, d, shares))
        con.execute("INSERT INTO invalid_delta (code,date,reason) VALUES (?,?,?)",
                    (code, dates[3], "折算日,无申赎含义"))
        con.commit()
        out = combined_core_description(con, dates[-1])
        # 过滤后 5 日窗口不应把折算日算入 → 变化率远小于 100%
        assert out["chg5d"] is None or abs(out["chg5d"]) < 50, (
            f"折算日不得放大头条变化: {out}")
        con.close()


class TestEmptyCdRender:
    """H4（2026-12-04 审计）：空 CD 渲染不得抛 TypeError。"""

    def test_empty_nt_renders(self):
        import tempfile
        from core.report_html import _write_html
        con = sqlite3.connect(":memory:"); con.row_factory = sqlite3.Row
        init_db(con)
        cd = {"dates": [], "nt": {}, "margin": []}
        with tempfile.TemporaryDirectory() as d:
            out = _write_html(con, "2026-12-04", [], {"label": "-", "chg5d": None},
                              cd, out_dir=d)
            assert out.exists()
        con.close()


class TestDateNormalization:
    """N-7（2026-12-04 审计）：日期必须归一化为 ISO,非法值丢弃。"""

    @pytest.mark.parametrize("raw,expected", [
        ("20261202", "2026-12-02"),
        ("2026-12-02", "2026-12-02"),
        ("2026-12-02 00:00:00", "2026-12-02"),
        (None, None),
        ("nan", None),
        ("", None),
        ("2026-13-45", None),
    ])
    def test_norm_date(self, raw, expected):
        from fetch.sources import norm_date
        assert norm_date(raw) == expected

    def test_norm_date_datetime_objects(self):
        import datetime as dt
        from fetch.sources import norm_date
        assert norm_date(dt.date(2026, 12, 2)) == "2026-12-02"
        assert norm_date(dt.datetime(2026, 12, 2, 15, 30)) == "2026-12-02"

    def test_szse_shares_normalizes_date(self, monkeypatch):
        """szse_shares 必须归一化日期（原 str() 会写入 '20261202' 脏日期）。"""
        import pandas as pd
        import fetch.sources as S

        class FakeAk:
            @staticmethod
            def fund_scale_daily_szse(start_date, end_date):
                return pd.DataFrame({"基金代码": ["159915"],
                                     "日期": ["20261202"],
                                     "基金份额": [1.0e8]})

        monkeypatch.setattr(S, "_akshare", lambda: FakeAk())
        out = S.szse_shares("20261201", "20261202")
        assert out == {"159915": {"2026-12-02": 1.0e8}}, f"日期未归一化: {out}"

    def test_szse_shares_drops_bad_date(self, monkeypatch):
        """非法日期必须丢弃而非写入脏值。"""
        import pandas as pd
        import fetch.sources as S

        class FakeAk:
            @staticmethod
            def fund_scale_daily_szse(start_date, end_date):
                return pd.DataFrame({"基金代码": ["159915", "159922"],
                                     "日期": ["2026-12-02", "not-a-date"],
                                     "基金份额": [1.0e8, 2.0e8]})

        monkeypatch.setattr(S, "_akshare", lambda: FakeAk())
        out = S.szse_shares("20261201", "20261202")
        assert out == {"159915": {"2026-12-02": 1.0e8}}


class TestMarginColumnGuard:
    """N-6（2026-12-04 审计）：margin 缺列必须降级不抛。"""

    def test_missing_date_column_degrades(self, monkeypatch):
        import pandas as pd
        import fetch.margin as M

        class FakeAk:
            @staticmethod
            def stock_margin_sse(start_date, end_date):
                return pd.DataFrame({"融资余额": [1.0e12]})  # 缺「信用交易日期」

        monkeypatch.setitem(__import__("sys").modules, "akshare", FakeAk)
        assert M.fetch_margin_sse("20261101", "20261203") == []

    def test_normal_columns_parse(self, monkeypatch):
        import pandas as pd
        import fetch.margin as M

        class FakeAk:
            @staticmethod
            def stock_margin_sse(start_date, end_date):
                return pd.DataFrame({"信用交易日期": ["20261202"],
                                     "融资余额": [1.0e12],
                                     "融券余量金额": [5.0e10]})

        monkeypatch.setitem(__import__("sys").modules, "akshare", FakeAk)
        rows = M.fetch_margin_sse("20261201", "20261203")
        assert len(rows) == 1
        assert rows[0]["date"] == "2026-12-02"
        assert rows[0]["fin_balance_yi"] == pytest.approx(1.0e4), "元→亿换算"


class TestJumpDayLocating:
    """M16（2026-12-04 审计）：断言必须定位跳变日,不能只测 `[-1]` 常态日。

    原夹具基础增量恒定,p90 退化为基础流量 → 常态日 q_evidence 也=1.0,
    跳变日与常态日无法区分,所有 `[-1]` 断言实际测的都是常态日。
    """

    def test_jump_day_has_higher_theta_than_normal_day(self):
        """跳变日 θ 与中枢都应显著高于常态日（量级维度真正生效）。"""
        by_date, idx_map = _build_series(90, jumps={80: {"510300": 30.0}}, idx_path="down")
        est = E.estimate_nt_series_refined(by_date, idx_map, 1.0)
        di = {d: i for i, d in enumerate(est["dates"])}
        # 跳变日 = dates 索引 80 对应的差分日
        jump_d = list(by_date)[80]
        assert jump_d in di, f"跳变日 {jump_d} 未出现在差分网格"
        ji = di[jump_d]
        assert est["daily"][ji] > 0, "跳变日应命中"
        assert est["hits"][ji], "跳变日应有命中明细"
        assert est["hits"][ji][0]["flow"] > 10, (
            f"跳变日 flow 应为大额: {est['hits'][ji][0]}")

    def test_normal_day_flow_far_below_jump(self):
        """常态日 flow 应远小于跳变日（量级维度区分度）。"""
        by_date, idx_map = _build_series(90, jumps={80: {"510300": 30.0}}, idx_path="down")
        est = E.estimate_nt_series_refined(by_date, idx_map, 1.0)
        di = {d: i for i, d in enumerate(est["dates"])}
        jump_i = di[list(by_date)[80]]
        jump_flow = est["hits"][jump_i][0]["flow"]
        normal_flows = [h[0]["flow"] for i, h in enumerate(est["hits"])
                        if h and i != jump_i]
        if normal_flows:
            assert max(normal_flows) < jump_flow / 10, (
                f"常态日 flow({max(normal_flows)}) 应远小于跳变日({jump_flow})")

    def test_interval_width_positive_on_small_flow(self):
        """L10：小流量命中日的区间宽度不得因 round 塌成 0。"""
        by_date, idx_map = _build_series(90, jumps={80: {"510300": 0.5}}, idx_path="down")
        est = E.estimate_nt_series_refined(by_date, idx_map, 1.0)
        for a, lo, hi_ in zip(est["active"], est["low"], est["high"]):
            if a:
                assert hi_ - lo > 0, f"活跃日区间宽度塌成 0: low={lo} high={hi_}"


class TestDrawdownEvidenceContinuity:
    """M15（2026-12-04 终审修）：回撤证据连续,不得在阈值处 0→0.6 阶跃。

    终审修：原测试在测试里重写映射公式（写死 start=-2.0）,只断言自己的实现——
    生产代码改了公式测试仍全绿。现改为调用生产函数,断言实际 hits 的 score 单调。
    """

    def test_production_dd_evidence_monotonic(self):
        """调用 estimate_nt_series_refined,断言实际 score 随回撤单调且无阶跃。"""
        scores = []
        for dd in (-2.9, -3.0, -3.1):
            # 构造:90 日平稳序列 + 第 88 日大额申购,指数按指定 dd 下跌
            by_date, idx_map = _build_series(90, jumps={88: {"510300": 30.0}}, idx_path="flat")
            # 覆盖最后一日指数为指定回撤
            dates = list(idx_map)
            base = idx_map[dates[-2]]
            idx_map[dates[-1]] = round(base * (1 + dd / 100), 2)
            est = E.estimate_nt_series_refined(by_date, idx_map, 1.0)
            hits = est["hits"][-1]
            scores.append(hits[0]["score"] if hits else 0.0)
        assert scores == sorted(scores), f"生产 score 应随回撤单调: {scores}"
        assert scores[1] - scores[0] < 0.15, f"阈值处不得阶跃: {scores}"
        assert scores[2] - scores[1] < 0.15, f"阈值处不得阶跃: {scores}"

    def test_constants_wired(self):
        """起坡点常量存在且被生产代码引用（防测试与实现脱钩）。"""
        assert E.REFINED_DD_START == -2.0
        assert E.REFINED_DD_FULL == -5.0
        src = Path(__file__).resolve().parents[1].joinpath('core/nt_estimate.py').read_text(encoding='utf-8')
        assert 'REFINED_DD_START' in src.split('def estimate_nt_series_refined')[1]

class TestThetaAboveOne:
    """M4（2026-12-04 审计）：θ>1 合法,不得截成 1.0。"""

    def test_theta_121_preserved(self):
        from core.nt_estimate import estimate_theta_active
        periods = {"p1": {"valid": True, "delta_nt_yi": 108.74, "theta": 1.211}}
        theta, n = estimate_theta_active(periods)
        assert theta == pytest.approx(1.211) and n == 1

    def test_mixed_theta_not_biased_to_one(self):
        """θ=0.6 与 θ=1.2 的均值应为 0.9（原实现截断后为 0.8,系统性偏高）。"""
        from core.nt_estimate import estimate_theta_active
        periods = {
            "p1": {"valid": True, "delta_nt_yi": 50.0, "theta": 0.6},
            "p2": {"valid": True, "delta_nt_yi": 60.0, "theta": 1.2},
        }
        theta, n = estimate_theta_active(periods)
        assert theta == pytest.approx(0.9) and n == 2




class TestCaptionConstantsBinding:
    """L11（2026-12-04 审计）：图注数字必须引用常量,不得硬编码。"""

    def test_no_hardcoded_policy_numbers(self):
        """终审修：扫描范围从 report_html 扩展到 publish_xhs（三处口径分叉风险）。"""
        root = Path(__file__).resolve().parents[1]
        src = (root / 'core/report_html.py').read_text(encoding='utf-8')
        pub = (root / 'scripts/publish_xhs.py').read_text(encoding='utf-8')
        # 模板里不得出现这些字面量（应全部是 {CONST} 插值）
        for bad in ('≥0.55 才命中', '0.45 + 0.55 × 证据分',
                    '1 期 40%、2 期 50%', '历史 90 分位'):
            assert bad not in src, f"图注仍硬编码: {bad}"
        # publish 文案同样不得硬编码策略数字
        for bad in ('≥0.55 命中', '×(0.45+0.55×证据分)',
                    '0/1期40%、2期50%'):
            assert bad not in pub, f"小红书文案仍硬编码: {bad}"

    def test_constants_referenced(self):
        src = Path(__file__).resolve().parents[1].joinpath('core/report_html.py').read_text(encoding='utf-8')
        for good in ('REFINED_HIT_SCORE', 'THETA_EVIDENCE_FLOOR',
                     'THETA_INTERVAL_LOW_1P', 'THETA_INTERVAL_LOW_2P',
                     'THETA_INTERVAL_LOW', 'ACTIVE_QUANTILE'):
            assert good in src, f"图注未引用常量: {good}"

    def test_rendered_caption_matches_constants(self):
        """渲染后的文案数字 == 常量值（防止插值写错）。"""
        import tempfile
        from core.report_html import _write_html
        import sqlite3
        from store.db import init_db
        con = sqlite3.connect(":memory:"); con.row_factory = sqlite3.Row; init_db(con)
        cd = {"dates": [], "nt": {}, "margin": []}
        with tempfile.TemporaryDirectory() as d:
            out = _write_html(con, "2026-12-04", [], {"label": "-", "chg5d": None}, cd, out_dir=d)
            html = out.read_text(encoding="utf-8")
        con.close()
        assert f"≥{E.REFINED_HIT_SCORE:.2f} 才命中" in html
        assert f"0/1期 {E.THETA_INTERVAL_LOW_1P * 100:.0f}%" in html
        # 终审修：M15 后文案为"连续映射",断言起坡点/满分点而非已失效的 TRIGGER
        assert f"回撤自 {abs(E.REFINED_DD_START):.0f}% 起坡" in html
        assert f"{abs(E.REFINED_DD_FULL):.0f}% 满分" in html


class TestOverseasSnapshot:
    """L13 终审（2026-12-04）：海外仪表不得是永不采集的死路径。

    终审修：原测试用 `2026-11-{i+1}` 造出 11-31~11-40 等非法日期,
    SQLite 不校验日期,恰好越过 30 行门槛 → 掩盖了 usNDX 只有 1 行历史的真 bug。
    """

    def test_usqqq_snapshot_with_valid_dates(self):
        import datetime as dt
        import sqlite3
        from store.db import init_db
        from core.config import INDEX_CODES
        from core.report import _overseas_snapshot
        assert "usQQQ.OQ" in INDEX_CODES, "海外指数必须在采集清单内"
        assert "usNDX" not in INDEX_CODES, "usNDX 只有 1 根 K 线,不可用于 60 日仪表"
        con = sqlite3.connect(":memory:"); con.row_factory = sqlite3.Row; init_db(con)
        d0 = dt.date(2026, 1, 1)
        for i in range(40):  # 合法连续日期
            d = (d0 + dt.timedelta(days=i)).isoformat()
            con.execute("INSERT INTO index_daily (index_code, date, close) VALUES (?, ?, ?)",
                        ("usQQQ.OQ", d, 100.0 + i))
        con.commit()
        out = _overseas_snapshot(con)
        assert "usQQQ.OQ" in out and out["usQQQ.OQ"]["name"] == "纳斯达克100(QQQ代理)"
        assert out["usQQQ.OQ"]["chg"] > 0
        con.close()

    def test_only_one_row_returns_empty(self):
        """负向：只有 1 行（usNDX 的真实情况）→ 仪表必须隐藏。"""
        import sqlite3
        from store.db import init_db
        from core.report import _overseas_snapshot
        con = sqlite3.connect(":memory:"); con.row_factory = sqlite3.Row; init_db(con)
        con.execute("INSERT INTO index_daily (index_code, date, close) VALUES (?, ?, ?)",
                    ("usQQQ.OQ", "2026-12-03", 100.0))
        con.commit()
        assert _overseas_snapshot(con) == {}, "历史不足 30 日时不得显示仪表"
        con.close()

    def test_no_kospi_dead_path(self):
        """KOSPI 无可用腾讯代码 → 不得保留永远为空的查询路径。"""
        src = Path(__file__).resolve().parents[1].joinpath('core/report.py').read_text(encoding='utf-8')
        i = src.find('def _overseas_snapshot')
        block = src[i:i+900]
        sql_lines = [l for l in block.splitlines() if 'index_code=' in l or 'WHERE index_code' in l]
        assert not any('kospi' in l.lower() for l in sql_lines), "KOSPI 死路径未清除"
        assert any("'usQQQ.OQ'" in l for l in sql_lines), "QQQ 代理查询未接入"

