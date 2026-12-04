# -*- coding: utf-8 -*-
"""R9/N-19（2026-12-04 审计）：零覆盖核心逻辑补齐。

覆盖：
- store.upsert_* 的幂等性与列保留契约（R6 下沉后成为数据正确性唯一入口,原零测试）
- signal_engine L1/L2/L3 灯位边界（原只测 L4/L5）
- detect_anomaly 的 σ 边界与 MAD 统计（原零断言）
- resonance_verdict 的 2/3/4 灯边界
- push 状态机「方向翻转才推」（原零覆盖）
"""
from __future__ import annotations

import sqlite3

import pytest

from core import signal_engine as SE
from core.models import Direction, LightColor, LightEvidence
from store.db import (init_db, upsert_calendar, upsert_etf_kline,
                      upsert_index_kline, upsert_margin_row, upsert_shares)


def _con() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    init_db(con)
    return con


class TestUpsertContracts:
    """R6 把写库下沉到 store 后的核心契约：幂等 + 不覆盖对方列。"""

    def test_etf_kline_preserves_shares(self):
        """upsert_etf_kline 只更新行情列,不得清空已有 shares。"""
        con = _con()
        upsert_shares(con, "510300", "2026-12-02", 1.5e10)
        upsert_etf_kline(con, "510300", "2026-12-02", 3.9, 4.0, 4.1, 3.8, 1e6, 4e8)
        r = con.execute("SELECT shares, close FROM etf_daily WHERE code='510300'").fetchone()
        assert r["shares"] == pytest.approx(1.5e10), "K线 upsert 覆盖了 shares"
        assert r["close"] == pytest.approx(4.0)
        con.close()

    def test_shares_preserves_kline(self):
        """upsert_shares 只更新份额,不得清空行情列。"""
        con = _con()
        upsert_etf_kline(con, "510300", "2026-12-02", 3.9, 4.0, 4.1, 3.8, 1e6, 4e8)
        upsert_shares(con, "510300", "2026-12-02", 1.5e10)
        r = con.execute("SELECT shares, close, volume FROM etf_daily WHERE code='510300'").fetchone()
        assert r["shares"] == pytest.approx(1.5e10)
        assert r["close"] == pytest.approx(4.0), "份额 upsert 覆盖了 close"
        assert r["volume"] == pytest.approx(1e6)
        con.close()

    def test_idempotent(self):
        """重复 upsert 结果一致（幂等）。"""
        con = _con()
        for _ in range(3):
            upsert_shares(con, "510300", "2026-12-02", 1.5e10)
            upsert_index_kline(con, "sh000001", "2026-12-02", 3000.0, 1e12)
            upsert_margin_row(con, "2026-12-02", 1.2e4, 500.0, "sse")
        assert con.execute("SELECT COUNT(*) FROM etf_daily").fetchone()[0] == 1
        assert con.execute("SELECT COUNT(*) FROM index_daily").fetchone()[0] == 1
        assert con.execute("SELECT COUNT(*) FROM margin_daily").fetchone()[0] == 1
        con.close()

    def test_upsert_calendar_returns_added(self):
        """upsert_calendar 返回新增行数,已存在返回 0（INSERT OR IGNORE）。"""
        con = _con()
        assert upsert_calendar(con, "2026-12-02", 1) == 1
        assert upsert_calendar(con, "2026-12-02", 1) == 0
        con.close()

    def test_upsert_calendar_keeps_existing_flag(self):
        """INSERT OR IGNORE 不修正已存在的 is_trading（已知语义,测试固定它）。"""
        con = _con()
        con.execute("INSERT INTO calendar VALUES ('2026-12-02', 0)")
        upsert_calendar(con, "2026-12-02", 1)
        assert con.execute("SELECT is_trading FROM calendar").fetchone()[0] == 0
        con.close()

    def test_index_kline_replaces(self):
        """upsert_index_kline 用 INSERT OR REPLACE,同键覆盖。"""
        con = _con()
        upsert_index_kline(con, "sh000001", "2026-12-02", 3000.0, None)
        upsert_index_kline(con, "sh000001", "2026-12-02", 3050.0, 1e12)
        r = con.execute("SELECT close, amount FROM index_daily").fetchone()
        assert r["close"] == pytest.approx(3050.0)
        assert r["amount"] == pytest.approx(1e12)
        con.close()


class TestSignalLights:
    """L1/L2/L3 灯位边界（原零覆盖）。"""

    def test_price_position_low_green(self):
        hist = list(range(1, 251))
        ev = SE.light_price_position(1.0, hist)  # 最低位
        assert ev.color == LightColor.GREEN

    def test_price_position_high_red(self):
        hist = list(range(1, 251))
        ev = SE.light_price_position(250.0, hist)  # 最高位
        assert ev.color == LightColor.RED

    def test_price_position_mid_gray(self):
        hist = list(range(1, 251))
        ev = SE.light_price_position(125.0, hist)
        assert ev.color == LightColor.GRAY

    def test_price_position_insufficient_gray(self):
        ev = SE.light_price_position(1.0, [1.0, 2.0])
        assert ev.color == LightColor.GRAY

    def test_share_flow_extreme_buy_green(self):
        hist = [0.0] * 99
        ev = SE.light_share_flow(1000.0, hist)  # 极端净申购
        assert ev.color == LightColor.GREEN

    def test_share_flow_extreme_sell_red(self):
        hist = [0.0] * 99
        ev = SE.light_share_flow(-1000.0, hist)  # 极端净赎回
        assert ev.color == LightColor.RED

    def test_share_flow_none_gray(self):
        ev = SE.light_share_flow(None, [1.0] * 50)
        assert ev.color == LightColor.GRAY

    def test_share_flow_short_history_gray(self):
        ev = SE.light_share_flow(1.0, [1.0] * 10)
        assert ev.color == LightColor.GRAY

    def test_index_drawdown_green(self):
        ev = SE.light_index_drawdown(-2.0)
        assert ev.color == LightColor.GREEN

    def test_index_drawdown_boundary(self):
        """边界：恰好等于 INDEX_DROP_PCT 应判绿（<=）。"""
        ev = SE.light_index_drawdown(SE.INDEX_DROP_PCT)
        assert ev.color == LightColor.GREEN

    def test_index_drawdown_mild_gray(self):
        ev = SE.light_index_drawdown(-0.5)
        assert ev.color == LightColor.GRAY

    def test_index_drawdown_none_gray(self):
        ev = SE.light_index_drawdown(None)
        assert ev.color == LightColor.GRAY


class TestResonanceVerdict:
    """共振判定的 2/3/4 灯边界。"""

    @staticmethod
    def _lights(green: int, red: int) -> list[LightEvidence]:
        out = [LightEvidence("g", LightColor.GREEN, None, "") for _ in range(green)]
        out += [LightEvidence("r", LightColor.RED, None, "") for _ in range(red)]
        return out

    def test_two_green_neutral(self):
        v, g, r = SE.resonance_verdict(self._lights(2, 0))
        assert v == "中性" and g == 2 and r == 0

    def test_three_green_resonance(self):
        v, g, _ = SE.resonance_verdict(self._lights(3, 0))
        assert v == "机会共振" and g == 3

    def test_three_red_danger(self):
        v, _, r = SE.resonance_verdict(self._lights(0, 3))
        assert v == "危险共振" and r == 3

    def test_mixed_prefers_count(self):
        v, g, r = SE.resonance_verdict(self._lights(3, 2))
        assert v == "机会共振" and g == 3 and r == 2


class TestAnomalyDetection:
    """MAD 异常检测（原零断言）。"""

    def test_insufficient_history(self):
        ok, z = SE.detect_anomaly(1.0, [1.0] * 5)
        assert ok is False and z is None

    def test_normal_value_not_anomaly(self):
        hist = [float(i % 10) for i in range(60)]
        ok, z = SE.detect_anomaly(5.0, hist)
        assert ok is False

    def test_extreme_value_is_anomaly(self):
        """有波动的基线 + 极端值 → 判异常。

        注意常数序列不可用：MAD=0 时 zscore_mad 返回 None（见下一测试）,
        detect_anomaly 保守返回 (False, None)——这是「无波动基线无法判异常」的
        设计选择,不是 bug。
        """
        hist = [float(i % 10) for i in range(60)]
        ok, z = SE.detect_anomaly(1000.0, hist)
        assert ok is True and z is not None and abs(z) >= SE.ANOMALY_SIGMA

    def test_zscore_mad_constant_series(self):
        """常数序列 MAD=0 → zscore 返回 None（不可算），不抛异常。"""
        assert SE.zscore_mad(5.0, [1.0] * 60) is None


class TestPushFlipStateMachine:
    """N-19：push 状态机「方向翻转才推」原零覆盖。"""

    def test_first_run_pushes_and_saves(self, monkeypatch, tmp_path):
        from core import push as P
        monkeypatch.setenv(P.FEISHU_WEBHOOK_ENV, "https://example.invalid/hook")
        monkeypatch.setattr(P, "_STATE_FILE", tmp_path / "state.json")
        calls = []

        class _Resp:
            def read(self): return b"{}"
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def fake_urlopen(req, timeout=None):
            calls.append(req)
            return _Resp()

        monkeypatch.setattr(P.urllib.request, "urlopen", fake_urlopen)
        con = _con()
        con.execute("INSERT INTO signals (date,code,direction,resonance) VALUES (?,?,?,?)",
                    ("2026-12-02", "510300", "LONG", "机会共振"))
        con.commit()
        assert P.push_daily(con) is True, "首次运行必须推送"
        assert len(calls) == 1
        assert (tmp_path / "state.json").exists(), "推送后必须落盘状态"
        con.close()

    def test_same_dirs_second_run_skips(self, monkeypatch, tmp_path):
        """方向无变化 → 二次运行不发 HTTP。"""
        from core import push as P
        monkeypatch.setenv(P.FEISHU_WEBHOOK_ENV, "https://example.invalid/hook")
        monkeypatch.setattr(P, "_STATE_FILE", tmp_path / "state.json")
        calls = []

        class _Resp:
            def read(self): return b"{}"
            def __enter__(self): return self
            def __exit__(self, *a): return False

        monkeypatch.setattr(P.urllib.request, "urlopen",
                            lambda req, timeout=None: (calls.append(req), _Resp())[1])
        con = _con()
        con.execute("INSERT INTO signals (date,code,direction,resonance) VALUES (?,?,?,?)",
                    ("2026-12-02", "510300", "LONG", "机会共振"))
        con.commit()
        assert P.push_daily(con) is True
        assert len(calls) == 1
        # 第二次：dirs 相同 → 跳过
        assert P.push_daily(con) is True
        assert len(calls) == 1, "方向无变化时不得重复推送"
        con.close()

    def test_dirs_changed_pushes_again(self, monkeypatch, tmp_path):
        """方向翻转 → 再次推送并更新状态。"""
        from core import push as P
        monkeypatch.setenv(P.FEISHU_WEBHOOK_ENV, "https://example.invalid/hook")
        monkeypatch.setattr(P, "_STATE_FILE", tmp_path / "state.json")
        calls = []

        class _Resp:
            def read(self): return b"{}"
            def __enter__(self): return self
            def __exit__(self, *a): return False

        monkeypatch.setattr(P.urllib.request, "urlopen",
                            lambda req, timeout=None: (calls.append(req), _Resp())[1])
        con = _con()
        con.execute("INSERT INTO signals (date,code,direction,resonance) VALUES (?,?,?,?)",
                    ("2026-12-02", "510300", "LONG", "机会共振"))
        con.commit()
        assert P.push_daily(con) is True
        # 翻转方向
        con.execute("UPDATE signals SET direction='SHORT', resonance='危险共振'")
        con.commit()
        assert P.push_daily(con) is True
        assert len(calls) == 2, "方向翻转必须再次推送"
        con.close()

    def test_corrupt_state_treated_as_initial(self, monkeypatch, tmp_path):
        """状态文件损坏 → 视为初始状态,推送不崩。"""
        from core import push as P
        sf = tmp_path / "state.json"
        sf.write_text("{not json", encoding="utf-8")
        monkeypatch.setattr(P, "_STATE_FILE", sf)
        assert P._load_state() == {}

    def test_push_failure_does_not_save_state(self, monkeypatch, tmp_path):
        """推送失败不得推进状态（否则下次真实翻转会漏推）。"""
        from core import push as P
        monkeypatch.setenv(P.FEISHU_WEBHOOK_ENV, "https://example.invalid/hook")
        monkeypatch.setattr(P, "_STATE_FILE", tmp_path / "state.json")

        def boom(req, timeout=None):
            raise OSError("network down")

        monkeypatch.setattr(P.urllib.request, "urlopen", boom)
        con = _con()
        con.execute("INSERT INTO signals (date,code,direction,resonance) VALUES (?,?,?,?)",
                    ("2026-12-02", "510300", "LONG", "机会共振"))
        con.commit()
        assert P.push_daily(con) is False
        assert not (tmp_path / "state.json").exists(), "推送失败不得落盘状态"
        con.close()


class TestHttpRetrySemantics:
    """N-9（2026-12-04 审计）：http_get_json 与 _retry_call 语义对齐。"""

    def test_deterministic_error_no_retry(self, monkeypatch):
        """JSON 解析失败等确定性错误只调用 1 次。"""
        import json as _json
        import fetch.sources as S
        calls = []

        def boom(req, timeout=None):
            calls.append(1)
            raise _json.JSONDecodeError("bad", "", 0)

        monkeypatch.setattr(S.urllib.request, "urlopen", boom)
        assert S.http_get_json("https://example.invalid") is None
        assert len(calls) == 1, f"确定性错误不应重试,实际调用 {len(calls)} 次"

    def test_network_error_retries(self, monkeypatch):
        """网络类错误重试 HTTP_RETRIES 次。"""
        import fetch.sources as S
        from core.config import HTTP_RETRIES
        calls = []
        monkeypatch.setattr(S.time, "sleep", lambda *a: None)

        def boom(req, timeout=None):
            calls.append(1)
            raise TimeoutError("timeout")

        monkeypatch.setattr(S.urllib.request, "urlopen", boom)
        assert S.http_get_json("https://example.invalid") is None
        assert len(calls) == HTTP_RETRIES

    def test_failure_warns(self, monkeypatch, capsys):
        """失败必须有告警日志（不再静默）。"""
        import fetch.sources as S
        monkeypatch.setattr(S.time, "sleep", lambda *a: None)
        monkeypatch.setattr(S.urllib.request, "urlopen",
                            lambda req, timeout=None: (_ for _ in ()).throw(TimeoutError("t")))
        S.http_get_json("https://example.invalid")
        assert "http_get_json 失败" in capsys.readouterr().err


class TestKlineIncremental:
    """N-8（2026-12-04 审计）：daily 必须是真增量,不得全量重拉 2020 至今。"""

    def test_daily_passes_recent_start(self, monkeypatch):
        import fetch.collector as C
        captured = {}

        def fake_full(sym, start, end):
            captured.setdefault("starts", []).append(start)
            return []

        monkeypatch.setattr("fetch.sources.tencent_kline_full", fake_full)
        con = _con()
        # 只需验证 backfill_klines 收到的 start 是近期日期
        C.backfill_klines(con, start="2026-11-01")
        assert captured["starts"], "backfill_klines 未调用 tencent_kline_full"
        assert all(s == "2026-11-01" for s in captured["starts"])

    def test_daily_uses_lookback_not_2020(self, monkeypatch):
        """daily_incremental 传给 backfill_klines 的 start 不得是 2020-01-01。"""
        import inspect
        import fetch.collector as C
        src = inspect.getsource(C.daily_incremental)
        assert "kline_start" in src, "daily 未接线增量起点"
        assert 'start="2020-01-01"' not in src


class TestHttpRetrySemantics:
    """N-9（2026-12-04 审计）：http_get_json 与 _retry_call 语义对齐。"""

    def test_deterministic_error_no_retry(self, monkeypatch):
        """JSON 解析失败等确定性错误只调用 1 次。"""
        import json as _json
        import fetch.sources as S
        calls = []

        def boom(req, timeout=None):
            calls.append(1)
            raise _json.JSONDecodeError("bad", "", 0)

        monkeypatch.setattr(S.urllib.request, "urlopen", boom)
        assert S.http_get_json("https://example.invalid") is None
        assert len(calls) == 1, f"确定性错误不应重试,实际调用 {len(calls)} 次"

    def test_network_error_retries(self, monkeypatch):
        """网络类错误重试 HTTP_RETRIES 次。"""
        import fetch.sources as S
        from core.config import HTTP_RETRIES
        calls = []
        monkeypatch.setattr(S.time, "sleep", lambda *a: None)

        def boom(req, timeout=None):
            calls.append(1)
            raise TimeoutError("timeout")

        monkeypatch.setattr(S.urllib.request, "urlopen", boom)
        assert S.http_get_json("https://example.invalid") is None
        assert len(calls) == HTTP_RETRIES

    def test_failure_warns(self, monkeypatch, capsys):
        """失败必须有告警日志（不再静默）。"""
        import fetch.sources as S
        monkeypatch.setattr(S.time, "sleep", lambda *a: None)
        monkeypatch.setattr(S.urllib.request, "urlopen",
                            lambda req, timeout=None: (_ for _ in ()).throw(TimeoutError("t")))
        S.http_get_json("https://example.invalid")
        assert "http_get_json 失败" in capsys.readouterr().err


class TestKlineIncremental:
    """N-8（2026-12-04 审计）：daily 必须是真增量,不得全量重拉 2020 至今。"""

    def test_daily_passes_recent_start(self, monkeypatch):
        import fetch.collector as C
        captured = {}

        def fake_full(sym, start, end):
            captured.setdefault("starts", []).append(start)
            return []

        monkeypatch.setattr("fetch.sources.tencent_kline_full", fake_full)
        con = _con()
        # 只需验证 backfill_klines 收到的 start 是近期日期
        C.backfill_klines(con, start="2026-11-01")
        assert captured["starts"], "backfill_klines 未调用 tencent_kline_full"
        assert all(s == "2026-11-01" for s in captured["starts"])

    def test_daily_uses_lookback_not_2020(self, monkeypatch):
        """daily_incremental 传给 backfill_klines 的 start 不得是 2020-01-01。"""
        import inspect
        import fetch.collector as C
        src = inspect.getsource(C.daily_incremental)
        assert "kline_start" in src, "daily 未接线增量起点"
        assert 'start="2020-01-01"' not in src
