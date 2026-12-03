# -*- coding: utf-8 -*-
"""飞书 webhook 推送（学 etf-tracker webhook 状态机：相邻有效运行间方向翻转才推送）。
密钥走环境变量 ETF_NTM_FEISHU_WEBHOOK,严禁硬编码/写日志。"""
from __future__ import annotations

import json
import os
import sqlite3
import urllib.request
from pathlib import Path

from core.config import FEISHU_WEBHOOK_ENV, PUSH_ON_FLIP_ONLY, DATA_DIR

_STATE_FILE = DATA_DIR / "last_signal_state.json"


def _load_state() -> dict:
    if _STATE_FILE.exists():
        try:
            return json.loads(_STATE_FILE.read_text("utf-8"))
        except Exception:
            return {}
    return {}


def _save_state(state: dict) -> None:
    _STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = _STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False), "utf-8")
    os.replace(tmp, _STATE_FILE)


def _direction_signature(con: sqlite3.Connection) -> dict:
    """最新「有信号日」各标方向 → 推送状态指纹（P1-2）。

    不能用 calendar 最新交易日：份额 T+1 披露,当日 K 线已有但份额未出,
    signals 为空 → dirs={} 会被误判成方向翻转并推送"空信号"。
    改为取 signals 表最新日,与报告 _latest_data_date 同源;无信号直接返回 {},
    由 push_daily 跳过推送。
    """
    last = con.execute("SELECT MAX(date) AS d FROM signals").fetchone()
    if not last or not last["d"]:
        return {}
    rows = con.execute(
        "SELECT code, direction, resonance FROM signals WHERE date=?", (last["d"],)
    ).fetchall()
    if not rows:  # 防御:MAX(date) 有值但无行,不应发生
        return {}
    return {"date": last["d"], "dirs": {r["code"]: [r["direction"], r["resonance"]] for r in rows}}


def _build_message(con: sqlite3.Connection, nt_card: dict | None = None) -> str | None:
    """nt_card 由 run_daily 从 CD 同源传入;None 时不再回退解析 HTML,
    改为提示缺失,原因见 P2-3（正则解析静默降级不可观测）。"""
    sig = _direction_signature(con)
    if not sig:
        return None
    lines = [f"📊 ETF 国家队监控 · {sig['date']}", ""]
    longs = [c for c, (d, _) in sig["dirs"].items() if d == "LONG"]
    shorts = [c for c, (d, _) in sig["dirs"].items() if d == "SHORT"]
    resonances = [(c, r) for c, (_, r) in sig["dirs"].items() if r != "中性"]
    if resonances:
        lines.append("共振信号：")
        lines += [f"  {c} {r}" for c, r in resonances[:8]]
    if longs:
        lines.append(f"看多标的方向: {', '.join(longs[:10])}")
    if shorts:
        lines.append(f"看空标的方向: {', '.join(shorts[:10])}")
    if not resonances and not longs and not shorts:
        lines.append("今日无共振/方向信号（中性）。")
    # 国家队区间口径（refined）：直接用 run_daily 传入的同源 card（P0-2/P2-3）。
    # 中枢/区间/θ/日期同一份对象,彻底消除网页与飞书两套口径、以及正则解析的静默失败。
    if nt_card:
        mid, lo, hi_ = nt_card.get("mid"), nt_card.get("low"), nt_card.get("high")
        when, eff = nt_card.get("date"), nt_card.get("theta")
        # R8(2026-12-03 审计)：只判 is not None。原 `lo or hi_` 假值判断会在
        # 区间全零时静默丢弃文案;全零是合法（该日无活跃归因）,必须如实渲染。
        if mid is not None and lo is not None and hi_ is not None:
            lines.append(f"国家队（{when}）：中枢 {mid:+,.0f} 亿，"
                         f"区间 {lo:+,.0f}~{hi_:+,.0f} 亿"
                         + (f"，θ={eff:.2f}" if eff else ""))
    lines.append("")
    lines.append("（份额变化仅证明大资金申赎；国家队为 ETF 级多证据估算区间，含非国家队资金，不构成投资建议）")
    return "\n".join(lines)


def push_daily(con: sqlite3.Connection, force: bool = False,
               nt_card: dict | None = None) -> bool:
    """推送主入口。方向翻转才推（PUSH_ON_FLIP_ONLY）,force 可强制。
    nt_card 由 run_daily 同源传入,避免反向解析 HTML。"""
    webhook = os.environ.get(FEISHU_WEBHOOK_ENV, "").strip()
    if not webhook:
        print(f"[push] 未配置 {FEISHU_WEBHOOK_ENV} 环境变量,跳过推送（本地报告仍生成）")
        return False
    cur = _direction_signature(con)
    if not cur:
        return False
    prev = _load_state()
    if PUSH_ON_FLIP_ONLY and not force:
        if prev.get("dirs") == cur.get("dirs"):
            print("[push] 方向无变化,按状态机跳过")
            return True  # 无变化不算失败
    msg = _build_message(con, nt_card=nt_card)
    if not msg:
        return False
    payload = {"msg_type": "text", "content": {"text": msg}}
    try:
        req = urllib.request.Request(
            webhook, data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as r:
            r.read()
        _save_state(cur)
        print("[push] 已推送飞书")
        return True
    except Exception as e:
        # 严禁把 webhook URL 打进日志;只打错误类型
        print(f"[push] 推送失败: {type(e).__name__}")
        return False
