# -*- coding: utf-8 -*-
"""每日盘后自动化入口（供 WorkBuddy automation / Windows 计划任务调用）。
调用链：增量采集 → 信号 → 报告 → 飞书推送（方向翻转才推）。
退出码: 0=正常 1=采集失败 2=全量BLOCKED
注意: Windows 计划任务调用时使用绝对路径; webhook 走环境变量。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from store.db import connect, init_db  # noqa: E402


def _should_fail_fetch(inc: dict) -> bool:
    """采集失败判定：份额是唯一信号源,全灭必须阻断推送。

    历史（2026-11-20/21）：akshare 因 CI runner 出口 IP 限流偶发全空,当时
    「三源全灭才 fail」导致整条链中断、报告不部署——单点失败应降级而非阻断是对的,
    但把份额与融资并列牺牲是错的（N-11,2026-12-04 审计）：
    - 份额变化是本项目唯一信号源（AGENTS「份额口径」红线）,份额全灭时
      combined_core_description / nt_estimate 全部基于陈旧数据;
    - K 线来自腾讯,几乎永远可用（backfill_klines 每日全量重拉 29 标的）,
      故「klines>0」不构成数据可用性;
    - 融资只影响 L5 灯,缺失应降级为灰灯,不应阻断。
    因此：份额为 0 → fail(不推送);融资为 0 → 软降级;K 线为 0 → 仍阻断（无行情）。
    """
    return inc.get("share_rows", 0) == 0 or inc.get("klines", 0) == 0


def main() -> int:
    con = connect()
    init_db(con)
    from fetch.collector import daily_incremental
    from core.report import run_daily
    inc = daily_incremental(con)
    # R8(2026-12-03 审计)：采集全灭时不得推送基于陈旧数据的信号。
    # 原实现先 run_daily(push=True) 再判失败,失败只体现在退出码,飞书已发出。
    fetch_failed = _should_fail_fetch(inc)
    result = run_daily(con, push=not fetch_failed)
    print(f"incremental: {inc}")
    print(f"daily: { {k: v for k, v in result.items() if k != 'report'} }")
    print(f"report: {result.get('report')}")
    if result.get("blocked_all"):
        return 2
    if fetch_failed:
        print("[daily_job] ERROR: K线/份额/融资全部采集失败,退出码 1", file=sys.stderr, flush=True)
        return 1
    if inc.get("margin_rows", 0) == 0:
        print("[daily_job] WARNING: 融资余额采集为空,L5 灯降级为灰灯（不阻断）",
              file=sys.stderr, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
