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

    def test_no_signals_skips_push(self):
        """signals 全空 → 指纹为空,主入口跳过推送。"""
        con = _con()
        con.execute("INSERT OR REPLACE INTO calendar VALUES ('2026-12-03',1)")
        assert P._direction_signature(con) == {}
        assert P.push_daily(con, force=True) is False  # 无 webhook 也是 False,但关键是 fingerprint 为空

    def test_empty_dirs_returns_empty(self):
        """MAX(date) 有值但无对应行（防御分支）→ 空指纹。"""
        con = _con()
        con.execute(
            "INSERT INTO signals (date, code, direction, resonance) VALUES (?,?,?,?)",
            ("2026-12-02", "510300", "LONG", "中性"),
        )
        con.execute("DELETE FROM signals")  # 模拟行被清理但统计缓存未更新
        # 直接测空表场景
        assert P._direction_signature(con) == {}
