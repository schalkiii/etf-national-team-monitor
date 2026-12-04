# -*- coding: utf-8 -*-
"""SQLite 存储层：WAL + 原子写入 + 建表迁移。
学 etf-tracker：临时文件 + os.replace + fsync。"""
from __future__ import annotations

import os
import sqlite3
import tempfile
from pathlib import Path

from core.config import DB_PATH, DATA_DIR

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY, value TEXT
);
CREATE TABLE IF NOT EXISTS etf_daily (
    code TEXT NOT NULL,
    date TEXT NOT NULL,
    open REAL, close REAL, high REAL, low REAL,
    volume REAL, amount REAL,
    shares REAL,
    adjust_factor REAL DEFAULT 1.0,
    PRIMARY KEY (code, date)
);
CREATE TABLE IF NOT EXISTS index_daily (
    index_code TEXT NOT NULL,
    date TEXT NOT NULL,
    close REAL,
    amount REAL,
    PRIMARY KEY (index_code, date)
);
CREATE TABLE IF NOT EXISTS margin_daily (
    date TEXT PRIMARY KEY,
    fin_balance_yi REAL,
    loan_balance_yi REAL,
    source TEXT
);
CREATE TABLE IF NOT EXISTS calendar (
    date TEXT PRIMARY KEY,
    is_trading INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL,
    date TEXT NOT NULL,
    direction TEXT NOT NULL,
    confidence TEXT,
    resonance TEXT,
    net_flow_yi REAL,
    flow_source TEXT,
    anomaly INTEGER DEFAULT 0,
    anomaly_sigma REAL,
    payload TEXT,              -- 完整 JSON(灯/依据/理由), 可回测可审计
    created_at TEXT DEFAULT (datetime('now','localtime'))
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_signal ON signals(code, date);
CREATE TABLE IF NOT EXISTS fund_holders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL,
    report_date TEXT NOT NULL,
    entity TEXT NOT NULL,
    shares_yi REAL NOT NULL,
    source TEXT DEFAULT '基金定期报告',
    UNIQUE (code, report_date, entity)
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    event_date TEXT NOT NULL,
    etype TEXT,                -- official/protective/surprise
    note TEXT
);
CREATE TABLE IF NOT EXISTS fetch_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT DEFAULT (datetime('now','localtime')),
    source TEXT, task TEXT,
    ok INTEGER, rows INTEGER,
    detail TEXT
);
CREATE INDEX IF NOT EXISTS idx_daily_code ON etf_daily(code, date);
"""


def connect(db_path: Path | None = None) -> sqlite3.Connection:
    path = Path(db_path or DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    # R6/C-11(2026-12-03 审计)：并发写等待,避免 CLI 残留进程持锁时直接
    # `database is locked` 失败（2026-12-03 实测踩坑）。
    con.execute("PRAGMA busy_timeout=30000")
    return con


# N-12(2026-12-04 审计)：真正的迁移骨架。_SCHEMA 全是 CREATE TABLE IF NOT EXISTS,
# 对已存在的表完全无效——data-snapshot 是长期存活的存量库,新增列时不会补列,
# init_db 静默成功随后查询抛 `no such column`。按版本号逐步执行 ALTER。
_MIGRATIONS: dict[int, list[str]] = {
    1: [],  # v0→v1：_SCHEMA 的 IF NOT EXISTS 已建齐,无需 ALTER
    # 2: ["ALTER TABLE etf_daily ADD COLUMN new_col REAL"],
}


def init_db(con: sqlite3.Connection) -> None:
    con.executescript(_SCHEMA)
    row = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    try:
        old_version = int(row["value"]) if row else 0
    except (TypeError, ValueError):
        # 手工改库/损坏导致非数字版本号 → 保守视为 0,重跑全部迁移
        print(f"[db] WARNING: schema_version 非数字({row['value']!r}),按 0 处理")
        old_version = 0
    for v in range(old_version + 1, SCHEMA_VERSION + 1):
        for stmt in _MIGRATIONS.get(v, []):
            con.execute(stmt)
    con.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version', ?)",
                (str(SCHEMA_VERSION),))
    con.commit()

    # ---- R6：写库集中到 store 层（fetch 只做请求与解析）----


def upsert_index_kline(con: sqlite3.Connection, code: str, d: str, close: float, amount: float | None) -> None:
    """指数日线 upsert（R6：原散落在 fetch/collector.py）。"""
    con.execute(
        "INSERT OR REPLACE INTO index_daily (index_code, date, close, amount) VALUES (?,?,?,?)",
        (code, d, close, amount),
    )


def upsert_etf_kline(con: sqlite3.Connection, code: str, d: str,
                     o: float, c: float, h: float, low: float, vol: float, amt: float | None) -> None:
    """ETF K 线 upsert（保留已有 shares,只更新行情列）。"""
    con.execute(
        """INSERT INTO etf_daily (code, date, open, close, high, low, volume, amount)
           VALUES (?,?,?,?,?,?,?,?)
           ON CONFLICT(code, date) DO UPDATE SET
             open=excluded.open, close=excluded.close, high=excluded.high,
             low=excluded.low, volume=excluded.volume, amount=excluded.amount""",
        (code, d, o, c, h, low, vol, amt),
    )


def upsert_margin_row(con: sqlite3.Connection, d: str, fin: float, loan: float, source: str) -> None:
    """两融日度 upsert（R6：原散落在 fetch/margin.py）。"""
    con.execute(
        """INSERT INTO margin_daily (date, fin_balance_yi, loan_balance_yi, source)
           VALUES (?,?,?,?)
           ON CONFLICT(date) DO UPDATE SET
             fin_balance_yi=excluded.fin_balance_yi,
             loan_balance_yi=excluded.loan_balance_yi, source=excluded.source""",
        (d, fin, loan, source),
    )


def upsert_calendar(con: sqlite3.Connection, d: str, is_trading: int = 1) -> int:
    """交易日日历 upsert（R6：原散落在 fetch/calendar.py）。返回新增行数。"""
    cur = con.execute("INSERT OR IGNORE INTO calendar VALUES (?, ?)", (d, is_trading))
    return cur.rowcount


def upsert_shares(con: sqlite3.Connection, code: str, d: str, shares: float) -> None:
    """ETF 份额 upsert（保留已有行情列,只更新份额）。"""
    con.execute(
        """INSERT INTO etf_daily (code, date, shares) VALUES (?,?,?)
           ON CONFLICT(code, date) DO UPDATE SET shares=excluded.shares""",
        (code, d, shares),
    )


def atomic_write(path: Path, data: bytes) -> None:
    """原子写文件：先写临时文件再 os.replace，外部并发读不会读到半截。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, str(path))
        # C-12(2026-12-03 审计)：fsync 父目录,确保掉电后 rename 持久。
        try:
            dir_fd = os.open(str(path.parent), os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass  # 某些文件系统不支持目录 fsync,不影响主流程
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def log_fetch(con: sqlite3.Connection, source: str, task: str, ok: bool, rows: int = 0,
              detail: str = "", commit: bool = True) -> None:
    """N-10(2026-12-04 审计)：commit 可选——调用方需要把「成功」日志与后续步骤
    （如 repair_existing）绑成一个事务时传 commit=False,避免先写「成功」再失败。"""
    con.execute(
        "INSERT INTO fetch_log (source, task, ok, rows, detail) VALUES (?,?,?,?,?)",
        (source, task, 1 if ok else 0, rows, detail[:500]),
    )
    if commit:
        con.commit()
