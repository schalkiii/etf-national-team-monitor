# -*- coding: utf-8 -*-
"""每日 ETF 报告 → 小红书图文发布。

流程：
  ① scripts/snapshot_charts_kwb.py 产出图表 PNG（前置,已单独运行；
     备选 scripts/snapshot_charts.py）
  ② 解析最新报告 CD,组装小红书文案（标题≤20字,正文≤1000字）
  ③ 调 xiaohongshu-mcp REST API (localhost:18060) 发布图文
     - 未登录时引导先跑 login 工具扫码
     - 默认仅自己可见（试发验证）,--public 正式发布

注意（2026-11-16 实测）：本脚本的 build_content()/选图逻辑仍可用，但 MCP 的
publish_content 在本机被创作者中心鉴权拒绝，发布须改走 kimi-webbridge + 真实 Edge
图形界面。详见 README「发布方法学补遗」。

用法：
  python scripts/publish_xhs.py                    # 试发（仅自己可见）
  python scripts/publish_xhs.py --public           # 正式公开发布
  python scripts/publish_xhs.py --title "..." --body "..."   # 自定义文案
"""
from __future__ import annotations

import argparse
import json
import re
import sys

# L11/终审修：文案策略数字引用单一真相,避免与网页/飞书口径分叉。
from core.nt_estimate import (
    REFINED_HIT_SCORE, THETA_EVIDENCE_FLOOR, THETA_INTERVAL_LOW,
    THETA_INTERVAL_LOW_2P, THETA_INTERVAL_LOW_1P, THETA_INTERVAL_HIGH,
)
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from core.config import REPORT_DIR  # noqa: E402

XHS_API = "http://127.0.0.1:18060/mcp"   # MCP JSON-RPC 端点（本机代理需 --noproxy）
TAGS = ["ETF", "国家队", "A股", "量化", "理财"]


def _mcp_call(name: str, arguments: dict | None = None, timeout: int = 30) -> dict:
    """调 xiaohongshu-mcp 的 MCP 工具（JSON-RPC over Streamable HTTP）。"""
    # ① urllib 默认走 HTTP_PROXY 环境变量,本地服务必须绕过
    # ② Streamable HTTP 要求 Accept 同时含 json 与 text/event-stream
    handlers = [urllib.request.ProxyHandler({})]
    opener = urllib.request.build_opener(*handlers)
    payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": name, "arguments": arguments or {}}}
    req = urllib.request.Request(
        XHS_API, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json",
                 "Accept": "application/json, text/event-stream"},
        method="POST")
    with opener.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def latest_report() -> Path:
    reports = [p for p in sorted(REPORT_DIR.glob("etf_ntm_*.html"))
               if p.stat().st_size > 1_000_000]
    if not reports:
        raise SystemExit("未找到内联版报告")
    return reports[-1]


def extract_cd(html_path: Path) -> dict:
    """从报告 HTML 解析 var CD = {...}。"""
    html = html_path.read_text(encoding="utf-8")
    m = re.search(r"var CD = (\{.*?\});\n", html, re.S)
    if not m:
        raise SystemExit("报告里未找到 CD 数据块")
    return json.loads(m.group(1))


def build_content(cd: dict, date: str) -> tuple[str, str]:
    """组装小红书文案（标题≤20字,正文≤1000字）。"""
    # R2(2026-12-03 审计)：与报告/飞书同源——一律从 cd["nt"]["card"] 取
    # 最近活跃日的中枢/区间/θ,不再用旧 P90 口径与全局 θ（对外三套口径矛盾）。
    nt = cd.get("nt", {})
    card = nt.get("card") or {}
    cum = (nt.get("cum") or [0])[-1] or 0
    n_buy = nt.get("n_buy", 0)
    n_sell = nt.get("n_sell", 0)
    mid = card.get("mid")
    low, high = card.get("low"), card.get("high")
    eff = card.get("theta")
    when = card.get("date") or nt.get("last_active") or date

    title = f"国家队ETF追踪 {date[5:].replace('-', '/')}"  # ≤20字

    body_lines = [
        f"📊 国家队 ETF 份额监控日报 · {date}",
        "",
        f"· 窗口累计估算净{'增持' if cum >= 0 else '减持'}：{abs(cum):,.0f} 亿",
        f"· 活跃交易日：{n_buy + n_sell} 天（买入 {n_buy} / 减持 {n_sell}）",
        f"· {when} 估算中枢：{mid:+,.0f} 亿" if mid is not None else f"· {when}：数据不足",
    ]
    if low is not None and high is not None:
        body_lines.append(f"· 归因区间：{low:+,.0f} ~ {high:+,.0f} 亿"
                          + (f"（θ_eff={eff:.2f}）" if eff is not None else ""))
    body_lines += [
        "",
        "图1：国家队估算净买入 + 核心宽基合计份额 + 上证指数",
        "图2：单基金详情（K线 + 份额日增量）",
        "图3-4：份额结构与 N 日轮动",
        "图5：两融余额（杠杆出清背景）",
        "图6-7：信号热力图 + 市场热度",
        "",
        "口径说明：活跃日 = ETF 级四证打分（净申购分位+指数回撤+收盘位置+超额量）"
        f"≥{REFINED_HIT_SCORE} 命中；归因 θ_eff = 锚点θ×"
        f"({THETA_EVIDENCE_FLOOR}+{1 - THETA_EVIDENCE_FLOOR}×证据分)，区间下限随锚点期数自适应"
        f"（0/1期{THETA_INTERVAL_LOW_1P * 100:.0f}%、2期{THETA_INTERVAL_LOW_2P * 100:.0f}%、"
        f"≥3期{THETA_INTERVAL_LOW * 100:.0f}%~全归因{THETA_INTERVAL_HIGH * 100:.0f}%），"
        "诚实表达含非国家队资金的不确定；"
        "静默日估算为 0，不冒充。数据源：交易所官方份额披露。",
        "",
        "#ETF #国家队 #A股 #量化 #理财",
    ]
    return title, "\n".join(body_lines)


def check_login() -> bool:
    try:
        result = _mcp_call("check_login_status")
        # M12(2026-12-04 审计)：JSON-RPC error 必须先判——原实现只在
        # result.content 里找「未登录」,error 响应无 content → 循环不执行
        # → 误判已登录并继续发布。
        if result.get("error"):
            print(f"[check_login] MCP error: {result['error']}")
            return False
        content = result.get("result", {}).get("content", [])
        if not content:
            return False  # 无内容视为未确认登录
        for item in content:
            text = item.get("text", "")
            if "未登录" in text or "❌" in text:
                return False
        return True
    except Exception:
        return False


def publish(title: str, body: str, images: list[Path], public: bool) -> dict:
    """调 xiaohongshu-mcp MCP 工具发布图文。

    visibility 参数为中文枚举（2026-11-09 实测）：
    公开可见 / 仅自己可见 / 仅互关好友可见
    """
    arguments = {
        "title": title,
        "content": body,
        "images": [str(p) for p in images],
        "tags": TAGS,
        "visibility": "公开可见" if public else "仅自己可见",
    }
    return _mcp_call("publish_content", arguments, timeout=180)


def main() -> None:
    ap = argparse.ArgumentParser(description="报告发布到小红书")
    ap.add_argument("--public", action="store_true", help="公开发布（默认仅自己可见）")
    ap.add_argument("--title", help="自定义标题")
    ap.add_argument("--body", help="自定义正文")
    ap.add_argument("--charts", help="图表目录（默认最新报告的 charts/）")
    args = ap.parse_args()

    report = latest_report()
    date = report.stem.replace("etf_ntm_", "")
    charts_dir = Path(args.charts) if args.charts else report.parent / "charts"
    # 仅匹配标准命名的 7 张图表（etf_ntm_<date>_NN_<name>.png），
    # 排除调试残留（*.viewport.png / *.vpN.png / *dbg*.png）以免被当作正图发布
    pat = re.compile(rf"^{re.escape(report.stem)}_\d{{2}}_[a-z]+\.png$")
    images = sorted(p for p in charts_dir.glob(f"{report.stem}_*.png") if pat.match(p.name))
    if not images:
        raise SystemExit("未找到图表 PNG,先运行: python scripts/snapshot_charts_kwb.py")

    if args.title and args.body:
        title, body = args.title, args.body
    else:
        cd = extract_cd(report)
        title, body = build_content(cd, date)

    # 长度合规校验（平台硬约束）
    if len(title) > 20:
        title = title[:20]
    if len(body) > 1000:
        body = body[:997] + "..."

    print(f"标题({len(title)}字): {title}")
    print(f"正文({len(body)}字) 图片({len(images)}张)")
    print(f"可见性: {'公开' if args.public else '仅自己'}")

    if not check_login():
        print("\n[!] 未登录。先运行登录工具扫码:")
        print(r"    C:\Users\qi.shao\.etf-ntm\xhs-mcp\xiaohongshu-login-windows-amd64.exe")
        raise SystemExit(1)

    result = publish(title, body, images, args.public)
    # M12(2026-12-04 审计)：发布失败必须非零退出——原实现只 print 截断 JSON,
    # 失败也 exit 0,CI/人工调用无法感知。
    err = result.get("error")
    is_err = bool(err) or bool(result.get("result", {}).get("isError"))
    if is_err:
        detail = json.dumps(err or result.get("result"), ensure_ascii=False)[:500]
        print(f"\n[!] 发布失败: {detail}", file=sys.stderr)
        raise SystemExit(1)
    print(f"\n发布成功: {json.dumps(result, ensure_ascii=False)[:300]}")


if __name__ == "__main__":
    main()
