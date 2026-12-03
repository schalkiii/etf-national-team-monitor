# -*- coding: utf-8 -*-
"""飞书推送状态机回归（P1-2）：方向指纹必须与报告口径同源。

- 份额 T+1 披露：calendar 最新交易日已有 K 线但 signals 为空时,
  不能误判为方向翻转推送"空信号"
- signals 表最新日才是有效信号日,dirs 为空一律跳过
"""
from __future__ import annotations

import sqlite3

from core import push as P
from store.db import init_db


def _con() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    init_db(con)
    return con


class TestDirectionSignature:
    def test_uses_signals_latest_not_calendar(self):
        """calendar 有更新交易日但 signals 停在旧日：指纹取 signals 最新日。"""
        con = _con()
        con.execute("INSERT OR REPLACE INTO calendar VALUES ('2026-12-02',1)")
        con.execute("INSERT OR REPLACE INTO calendar VALUES ('2026-12-03',1)")
        con.execute(
            "INSERT INTO signals (date, code, direction, resonance) VALUES (?,?,?,?)",
            ("2026-12-02", "510300", "LONG", "机会共振"),
        )
        sig = P._direction_signature(con)
        assert sig["date"] == "2026-12-02", "不应取 calendar 最新日 12-03"
        assert "510300" in sig["dirs"]

    def test_no_signals_skips_push(self, monkeypatch, tmp_path):
        """R10：signals 全空 → 不发起 HTTP 请求（真验证,不再靠无 webhook 的 False）。"""
        monkeypatch.setenv(P.FEISHU_WEBHOOK_ENV, "https://example.invalid/hook")
        calls = []
        monkeypatch.setattr(P.urllib.request, "urlopen",
                            lambda *a, **k: calls.append(a) or (_ for _ in ()).throw(AssertionError))
        monkeypatch.setattr(P, "_STATE_FILE", tmp_path / "state.json")
        con = _con()
        con.execute("INSERT OR REPLACE INTO calendar VALUES ('2026-12-03',1)")
        assert P._direction_signature(con) == {}
        assert P.push_daily(con, force=True) is False
        assert calls == [], "空指纹必须跳过推送,不得发起任何 HTTP 请求"

    def test_defensive_no_rows_for_max_date(self):
        """R10：真覆盖 MAX(date) 有值但查询无行的防御分支（轻量假连接）。"""
        class Cur:
            def __init__(self, one=None, all_rows=()):
                self._one, self._all = one, all_rows
            def fetchone(self): return self._one
            def fetchall(self): return self._all

        class FakeCon:
            def execute(self, sql, *args):
                if "SELECT MAX(date)" in sql:
                    return Cur(one={"d": "2026-12-02"})
                if "SELECT code, direction, resonance FROM signals" in sql:
                    return Cur(all_rows=[])  # MAX 有值但无行 → 防御分支
                raise AssertionError(f"unexpected sql: {sql}")

        assert P._direction_signature(FakeCon()) == {}, "防御分支必须返回空指纹"
