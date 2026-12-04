# -*- coding: utf-8 -*-
"""国家队每日净买入估算（纯函数,无 I/O）——report 与推送摘要共用的算法层。

双模式：estimate_nt_series（legacy 全池聚合判定）+ estimate_nt_series_refined
（ETF 级多证据判定 + 连续 θ + 区间口径）。report 默认走 refined。

双口径设计（口径诚实原则,学 etf-tracker BLOCKED 纪律:不确定就不给数字）：
  ① 活跃日口径：当日核心宽基总净申购处于历史高分位(≥90分位)且处于护盘语境
     （指数回撤 or 强护盘）→ 判定国家队活跃,估算 = 总净申购 × θ_active
     θ_active 取锚点标定过的建仓期 θ（无锚点时保守取 1.0,即全归因,并在图注声明）
  ② 静默日：估算 = 0,不冒充。

活跃日判定（行为模式约束：量级 + 语境缺一不可,拒绝把牛市抢筹标成国家队）：
  买入日: |总净申购| ≥ p90 且 当日指数下跌（回撤期放量）; 或 强护盘语境(指数跌>1% 且净申购>0)
  卖出日: 反弹日大额净赎回（指数上涨且总净赎回 ≥ p90,疑似撤退兑现）
"""
from __future__ import annotations

# ----------------------------------------------------------------
# 判定参数（集中管理,与 report 图注口径一致）
# ----------------------------------------------------------------
ACTIVE_P90_MIN_DAYS = 60     # 样本 <60 日时 p90 不可估,活跃日判定整体关闭
ACTIVE_QUANTILE = 0.90       # 总净申购量级分位门槛
STRONG_PROTECT_DROP_PCT = -1.0   # 强护盘语境: 指数单日跌幅 ≤ -1%
THETA_ACTIVE_CLAMP = (0.2, 1.5)  # θ_active 截断区间（M4:上限 1.0→1.5,允许 θ>1 的合法语义）
# 注：P1-5 曾把下界 0.5→0.2;M4 把上限放宽到 THETA_ACTIVE_MAX_RAW,避免把"国家队增持超总增量"(θ>1)压成全归因。
THETA_ACTIVE_MIN_DELTA_NT = 5.0  # 建仓期国家队增量 <5 亿份的锚点区间不参与均值
THETA_ACTIVE_MAX_RAW = 1.5       # 原始 θ >1.5 的区间不参与均值(异常外推)

# ----------------------------------------------------------------
# 精细化参数（refined 模式：ETF 级多证据判定 + 连续 θ + 区间口径）
# ----------------------------------------------------------------
REFINED_MIN_DAYS = 60             # 单 ETF 自身历史样本 <60 日 → p90 不可估,该 ETF 不参与 refined
REFINED_Q_FULL = 1.0              # flow / 自身 p90 ≥1 → 量级证据满分
# M15(2026-12-04 终审修)：连续映射起坡点。原 REFINED_DD_TRIGGER=-3.0 在
# M15 后已不参与计算（仅文案引用）,实为死常量;保留为文档语义并新增 START。
REFINED_DD_TRIGGER = -3.0         # 历史触发点（文档语义,算法已改连续映射）
REFINED_DD_START = -2.0           # 连续映射起坡点（M15）
REFINED_BULL_DISCOUNT = 0.6       # 牛市抢筹误标抑制系数（L11 常量化）
REFINED_DD_FULL = -5.0            # 回撤证据满分（≤-5%）
REFINED_VOL_TRIGGER = 1.0         # 超额量触发（当日成交额 / 20日均 >1）
REFINED_VOL_FULL = 2.0            # 超额量证据满分（≥2x）
REFINED_HIT_SCORE = 0.55          # 证据分命中阈值（量级 0.55 + 辅证据 ≥0）
W_Q = 0.55                        # 量级证据权重（主证据）
W_DD = 0.20                       # 回撤语境权重
W_POS = 0.15                      # 收盘位置权重（尾盘拉升形态）
W_VOL = 0.10                      # 超额量权重
THETA_EVIDENCE_FLOOR = 0.45       # θ_eff = θ_active × (floor + (1-floor)×score)
# R1(2026-12-03 审计)：区间下限系数随锚点样本数自适应,三档集中管理。
THETA_INTERVAL_LOW = 0.60         # ≥3 期锚点:区间下限系数（× θ_active × flow）
THETA_INTERVAL_LOW_2P = 0.50      # 2 期锚点
THETA_INTERVAL_LOW_1P = 0.40      # 0/1 期锚点（样本越少区间越宽）
THETA_INTERVAL_HIGH = 1.00        # 区间上限系数（全归因上界）


def estimate_theta_active(theta_by_period: dict[str, dict]) -> tuple[float, int]:
    """θ_active：取所有锚点区间里 ΔNT>0 的正建仓期 θ 均值。

    参数为 calibration.estimate_theta 的输出（{period: {theta, delta_nt_yi, valid,...}}）。
    返回 (theta_active, 参与均值的建仓期数)。无有效区间时返回 (1.0, 0)——全归因,
    不冒充已标定。

    M4(2026-12-04 审计)：原实现 `min(theta, 1.0)` 把 θ>1 截成 1.0 参与均值,
    系统性抬高 θ_active。θ>1 是合法语义（国家队增持超总增量、同期他人净赎回,
    calibration.py 与 README 均已明确）,真实库 2025Q1 θ=1.211 被压成 1.0。
    改为保留原值参与均值,clamp 上限放宽到 THETA_ACTIVE_MAX_RAW=1.5。
    """
    active_thetas = []
    for v in theta_by_period.values():
        if (v.get("valid") and v.get("delta_nt_yi", 0) > THETA_ACTIVE_MIN_DELTA_NT
                and v.get("theta") and 0 < v["theta"] <= THETA_ACTIVE_MAX_RAW):
            active_thetas.append(v["theta"])  # M4：不再截断
    if not active_thetas:
        return 1.0, 0
    # 终审修：θ>1.5 的区间已在上面过滤,均值恒 <=THETA_ACTIVE_MAX_RAW,
    # 上限 clamp 不可达。直接用 MAX_RAW 作上界,消除恒假分支。
    lo, hi = THETA_ACTIVE_CLAMP[0], THETA_ACTIVE_MAX_RAW
    return round(min(max(sum(active_thetas) / len(active_thetas), lo), hi), 3), len(active_thetas)


# H1(2026-12-04 审计)：invalid_delta 的 reason 语义决定差分是否可用。
# 折算日(splits)的 shares 是折算后真实值,前后同为折算后口径 → 次日差分有效;
# 披露噪声(noise)的 shares 本身不可信 → 当日与次日差分都必须丢弃。
INVALID_REASON_NOISE_KEYWORD = "噪声"


def _skip_pair(invalid_reasons: dict | None, code: str, d0: str, d1: str) -> bool:
    """H1：判断 (code, d0→d1) 这条差分是否应丢弃。

    - d1 命中 invalid_delta → 丢弃（当日份额无申赎含义）
    - d0 命中且 reason 为噪声 → 丢弃（基准值不可信）
    - d0 命中且 reason 为折算 → 保留（前后同为折算后口径,差分有效）
    """
    if not invalid_reasons:
        return False
    if (code, d1) in invalid_reasons:
        return True
    r0 = invalid_reasons.get((code, d0))
    return bool(r0 and INVALID_REASON_NOISE_KEYWORD in str(r0))


def interval_low_coeff(n_anchor_periods: int | None) -> float:
    """区间下限系数随锚点样本自适应（P1-5）。

    样本越少,θ 不确定性越大,区间下限越低（越宽）：0/1 期→0.40,2 期→0.50,≥3 期→0.60。
    n 为 None 时取 0.60（向后兼容直接调用 refined 的场景）。
    """
    if n_anchor_periods is None:
        return THETA_INTERVAL_LOW
    if n_anchor_periods >= 3:
        return THETA_INTERVAL_LOW
    if n_anchor_periods == 2:
        return THETA_INTERVAL_LOW_2P
    return THETA_INTERVAL_LOW_1P


def _p90_threshold(total_series: list[float]) -> float | None:
    """|总净申购| 的 90 分位门槛；样本不足时返回 None（判定关闭）。"""
    abs_series = [abs(v) for v in total_series]
    if len(abs_series) < ACTIVE_P90_MIN_DAYS:
        return None
    return sorted(abs_series)[int(len(abs_series) * ACTIVE_QUANTILE)]


def is_active_day(total_flow: float, idx_chg: float | None, p90: float | None) -> bool:
    """单日活跃判定（买入或卖出方向通用）。idx_chg=None（指数数据缺失）→ 静默日。"""
    if idx_chg is None:
        return False
    if total_flow > 0:
        if p90 is not None and abs(total_flow) >= p90 and idx_chg < 0:
            return True  # 回撤期放量申购
        if idx_chg <= STRONG_PROTECT_DROP_PCT:
            return True  # 强护盘语境(跌>1%仍净申购)
    elif total_flow < 0:
        if idx_chg > 0 and p90 is not None and abs(total_flow) >= p90:
            return True  # 反弹日大额净赎回(疑似撤退兑现)
    return False


def estimate_nt_series(by_date: dict[str, dict[str, tuple[float, float]]],
                       idx_map: dict[str, float],
                       theta_active: float,
                       invalid_reasons: dict[tuple[str, str], str] | None = None) -> dict:
    """国家队估算主入口（纯函数）。

    参数：
      by_date: {date: {code: (复权份额, 当日收盘)}} —— 调用方已过滤 invalid_delta
      idx_map: {date: 上证收盘}（涨跌计算用）
      theta_active: estimate_theta_active 输出

    返回：
      daily/cum/total/active/date 系列（差分日网格,与披露日网格不同）
      n_buy/n_sell/last_active 汇总字段
    """
    sorted_dates = sorted(by_date)
    total_series: list[float] = []
    date_series: list[str] = []
    for i in range(1, len(sorted_dates)):
        d0, d1 = sorted_dates[i - 1], sorted_dates[i]
        prev_map, cur_map = by_date[d0], by_date[d1]
        total_flow = 0.0
        for code, (s, px) in cur_map.items():
            if code in prev_map and not _skip_pair(invalid_reasons, code, d0, d1):
                total_flow += (s - prev_map[code][0]) / 1e8 * px
        total_series.append(total_flow)
        date_series.append(d1)

    p90 = _p90_threshold(total_series)
    nt_daily, nt_cum, nt_total, nt_flags = [], [], [], []
    cum = 0.0
    for i, d1 in enumerate(date_series):
        tf = total_series[i]
        # 首差分日（i=0）前一交易日在差分网格之外 → idx_chg=None（静默,不冒充）。
        # 注意不能用 date_series[i-1] 的无保护形式：i=0 时负索引回绕到末日（曾致首日误标活跃）。
        # R8：统一用 date_series[i-1] 并显式守卫 i>0,与 refined 同语义。
        idx_prev = date_series[i - 1] if i > 0 else None
        prev_c = idx_map.get(idx_prev) if idx_prev else None
        cur_c = idx_map.get(d1)
        idx_chg = (cur_c / prev_c - 1) * 100 if (prev_c and cur_c) else None
        active = is_active_day(tf, idx_chg, p90)
        nt_flow = round(tf * theta_active, 1) if active else 0.0
        nt_total.append(round(tf, 1))
        nt_daily.append(round(nt_flow, 1))
        nt_flags.append(1 if active else 0)
        cum += nt_flow
        nt_cum.append(round(cum, 2))

    return {
        "daily": nt_daily, "cum": nt_cum, "total": nt_total, "active": nt_flags,
        "dates": date_series,
        "n_active": sum(nt_flags),
        "n_buy": sum(1 for v in nt_daily if v > 0),
        "n_sell": sum(1 for v in nt_daily if v < 0),
        "last_active": next((d for d, v in reversed(list(zip(date_series, nt_daily))) if v != 0), None),
    }


def _drawdown_from_series(series: dict[str, float], date: str, window: int = 20) -> float | None:
    """距过去 window 日（含当日）最高收的回撤%（负值）；无可比数据返回 None。"""
    ds = sorted(d for d in series if d <= date and series[d])
    if date not in series or not ds:
        return None
    end = ds.index(date)
    win = ds[max(0, end - window + 1): end + 1]
    hi = max(series[d] for d in win)
    return (series[date] / hi - 1) * 100 if hi else None


def estimate_nt_series_refined(
        by_date: dict[str, dict[str, tuple[float, float]]],
        idx_map: dict[str, float],
        theta_active: float,
        idx_by_code: dict[str, dict[str, float]] | None = None,
        etf_features: dict[str, dict[str, dict]] | None = None,
        n_anchor_periods: int | None = None,
        invalid_reasons: dict[tuple[str, str], str] | None = None) -> dict:
    """精细化估算主入口（纯函数,refined 模式）。

    与 legacy 三点区别：
      ① 判定下沉 ETF 级：每只标的用自身历史 |净申购| p90 + 回撤语境 + 收盘位置
         + 超额量多证据评分,score≥REFINED_HIT_SCORE 才计入——不再全池一把尺。
      ② 归因连续化：θ_eff = θ_active × (floor + (1-floor)×score),证据越强越接近
         全归因,弱证据日自动打折——不再是 0/1 开关。
      ③ 输出区间：low/high = 中枢×(自适应下限/1.00),下限随锚点期数
         0/1期 0.40、2期 0.50、≥3期 0.60（R1 口径,与图注/AGENTS 同源）,
         诚实表达"含非国家队资金"的不确定。

    参数：
      idx_by_code: {code: {date: 跟踪指数收盘}} —— 回撤语境;缺失退化用上证
      etf_features: {code: {date: {"pos": 收盘位置0~1, "vol_ratio": 成交额/20日均}}}
                    —— 形态与量能辅证据;缺失项取中性值(pos=0.5, vol_ratio=1.0)
      n_anchor_periods: 有效锚点建仓期数,决定区间下限档位;None 取 ≥3 期默认 0.60

    返回：legacy 字段 + low/high/theta_daily/hits（逐日命中明细,可审计）。
    """
    idx_by_code = idx_by_code or {}
    etf_features = etf_features or {}
    sorted_dates = sorted(by_date)

    # 1) 逐 ETF 逐日净申购（亿元）
    codes = {c for day in by_date.values() for c in day}
    flows_by_code: dict[str, dict[str, float]] = {c: {} for c in codes}
    for i in range(1, len(sorted_dates)):
        d0, d1 = sorted_dates[i - 1], sorted_dates[i]
        prev_map, cur_map = by_date[d0], by_date[d1]
        for code, (s, px) in cur_map.items():
            if code in prev_map and not _skip_pair(invalid_reasons, code, d0, d1):
                flows_by_code[code][d1] = (s - prev_map[code][0]) / 1e8 * px

    low_coeff = interval_low_coeff(n_anchor_periods)

    # 2) 每 ETF 自身 p90（样本不足→None,该标的量级证据取中性 0.5）
    p90_by_code: dict[str, float | None] = {}
    for code, fmap in flows_by_code.items():
        vals = [abs(v) for v in fmap.values()]
        p90_by_code[code] = (_p90_threshold(vals)
                             if len(vals) >= REFINED_MIN_DAYS else None)

    date_series = sorted({d for fmap in flows_by_code.values() for d in fmap})
    total_series = [sum(fmap.get(d1, 0.0) for fmap in flows_by_code.values())
                    for d1 in date_series]
    p90_global = _p90_threshold(total_series)

    nt_daily, nt_cum, nt_total, nt_flags = [], [], [], []
    nt_low, nt_high, nt_theta_daily, nt_hits = [], [], [], []
    cum = 0.0
    for di, d1 in enumerate(date_series):
        # R8(2026-12-03 审计)：idx_prev 必须取「差分网格」前一交易日。
        # 原 sorted_dates[di] 是「披露网格」按位置取值,当某标的缺日前一日时
        # date_series 与 sorted_dates 位置错位,idx_chg 会用错基准日。
        # 首日 di=0 显式 None（避免 Python 负索引回绕到末日）。
        idx_prev = date_series[di - 1] if di > 0 else None
        prev_c = idx_map.get(idx_prev) if idx_prev else None
        cur_c = idx_map.get(d1)
        idx_chg = (cur_c / prev_c - 1) * 100 if (prev_c and cur_c) else None

        day_total = total_series[di]
        nt_total.append(round(day_total, 1))

        # 卖出日：沿用 legacy 聚合判据（卖出方向精细化待锚点丰富后再做）
        if (day_total < 0 and idx_chg is not None and idx_chg > 0
                and p90_global is not None and abs(day_total) >= p90_global):
            nt_flow = round(day_total * theta_active, 2)
            nt_flags.append(1)
            nt_theta_daily.append(theta_active)
            nt_hits.append([{"code": "ALL", "flow": round(day_total, 1),
                             "score": 1.0, "theta": theta_active, "reason": "sell"}])
            # 卖出日 nt_flow<0：全归因更负为下界，60% 归因更接近 0 为上界，
            # 必须排序保证 low <= high（卡片/推送按 low~high 顺序展示）。
            lo_r, hi_r = round(nt_flow, 2), round(nt_flow * low_coeff, 2)
            nt_low.append(min(lo_r, hi_r))
            nt_high.append(max(lo_r, hi_r))
        else:
            # 买入日：ETF 级多证据评分 + 连续 θ
            contrib = low = high = weighted_theta = hit_weight = 0.0
            hits = []
            for code in codes:
                flow = flows_by_code[code].get(d1, 0.0)
                if flow <= 0:
                    continue
                p90_i = p90_by_code.get(code)
                # H2(2026-12-04 审计)：p90 不可估(样本<60日)时不得参与命中。
                # 原实现取常数 0.5,恰好使 score = 0.55×0.5 + 0.20×1.0(深跌) + 0.15×0.5
                # = 0.55 = REFINED_HIT_SCORE,`<` 比较不成立 → 微小申购被按 75% 归因。
                # 量级证据缺失时无法判断"是否达历史 p90",该标的不应计入。
                if not p90_i or p90_i <= 0:
                    continue
                q_evidence = min(REFINED_Q_FULL, flow / p90_i)

                dd = _drawdown_from_series(idx_by_code.get(code) or idx_map, d1)
                # M15(2026-12-04 审计)：原实现是 0→0.6 阶跃（dd=-2.99→0,
                # dd=-3.00→min(1,3/5)=0.6）,乘 W_DD=0.2 后得分跳 0.12,
                # 足以把某些标的从 0.43 推过 0.55 门槛。与量能证据的连续斜坡不同构。
                # 改为连续映射：-2% 起坡、-5% 满分,中间线性。
                if dd is None:
                    dd_evidence = 0.0
                else:
                    _dd_start = REFINED_DD_START  # 连续映射起坡点
                    _dd_span = abs(REFINED_DD_FULL) - abs(_dd_start)  # 5-2=3
                    dd_evidence = min(1.0, max(0.0, (abs(dd) - abs(_dd_start)) / _dd_span))

                feat = (etf_features.get(code) or {}).get(d1) or {}
                pos = feat.get("pos", 0.5)
                vol_ratio = feat.get("vol_ratio", 1.0)
                vol_evidence = (min(1.0, (vol_ratio - REFINED_VOL_TRIGGER)
                                    / (REFINED_VOL_FULL - REFINED_VOL_TRIGGER))
                                if vol_ratio > REFINED_VOL_TRIGGER else 0.0)

                # 上涨日语境约束：指数收红且无回撤语境、无尾盘拉升形态时,
                # 大额申购更可能是牛市抢筹而非护盘 → 量级证据打折（防误标）。
                # 真实护盘日（如 11-23 上证收红但中证500/1000 深跌）跟踪指数回撤
                # 证据 >0,不触发打折,仍能被识别。
                pos_evidence = min(1.0, max(0.0, pos))
                if (idx_chg is not None and idx_chg > 0
                        and dd_evidence == 0.0 and pos_evidence < 0.7):
                    q_evidence *= REFINED_BULL_DISCOUNT
                score = (W_Q * q_evidence + W_DD * dd_evidence
                         + pos_evidence * W_POS + W_VOL * vol_evidence)
                if score < REFINED_HIT_SCORE:
                    continue
                theta_eff = theta_active * (THETA_EVIDENCE_FLOOR
                                            + (1 - THETA_EVIDENCE_FLOOR) * score)
                contrib += flow * theta_eff
                low += flow * theta_active * low_coeff
                high += flow * theta_active * THETA_INTERVAL_HIGH
                weighted_theta += theta_eff * flow
                hit_weight += flow
                hits.append({"code": code, "flow": round(flow, 1),
                             "score": round(score, 3), "theta": round(theta_eff, 3),
                             "q": round(q_evidence, 3),
                             "dd": round(dd, 2) if dd is not None else None,
                             "pos": round(pos, 3), "vol": round(vol_ratio, 2)})
            hits.sort(key=lambda h: -h["flow"])
            # L10：中枢与区间统一 2 位小数,否则 round 精度不一致会让
            # low <= mid <= high 在小流量日被破坏。
            nt_flow = round(contrib, 2)
            nt_flags.append(1 if hits else 0)
            nt_theta_daily.append(round(weighted_theta / hit_weight, 3) if hit_weight else 0.0)
            nt_hits.append(hits)
            # L10/M16(2026-12-04 审计)：区间保留 2 位小数——原 round(...,1) 在小流量
            # 命中日会把 low 与 high round 到同值,区间宽度塌成 0,丢失不确定性表达。
            # 同时保证 low <= high（买入日 low 用 low_coeff<1,恒成立;卖出日已单独排序）。
            lo_r, hi_r = round(low, 2), round(high, 2)
            nt_low.append(min(lo_r, hi_r))
            nt_high.append(max(lo_r, hi_r))

        nt_daily.append(nt_flow)
        cum += nt_flow
        nt_cum.append(round(cum, 2))

    return {
        "daily": nt_daily, "cum": nt_cum, "total": nt_total, "active": nt_flags,
        "dates": date_series,
        "low": nt_low, "high": nt_high,
        "theta_daily": nt_theta_daily, "hits": nt_hits,
        "n_active": sum(nt_flags),
        "n_buy": sum(1 for v in nt_daily if v > 0),
        "n_sell": sum(1 for v in nt_daily if v < 0),
        "last_active": next((d for d, v in reversed(list(zip(date_series, nt_daily))) if v != 0), None),
    }


def align_to_grid(nt_est: dict, grid_dates: list[str]) -> dict[str, list]:
    """差分日网格 → 披露日网格对齐。

    daily 缺失日补 0（非活跃日本就是零,不冒充）;total（全市场对照柱）缺失日
    补 None（无差分数据 ≠ 净申购为零,echarts 对 null 自动跳过不画柱）;
    cum 缺失日用前值填充（阶梯连续,避免折线断裂）。"""
    nt_by_date = dict(zip(nt_est["dates"], zip(nt_est["daily"], nt_est["cum"],
                                               nt_est["total"], nt_est["active"])))
    daily_a = [nt_by_date.get(d, (0.0, None, None, 0))[0] for d in grid_dates]
    cum_a = [nt_by_date.get(d, (0.0, None, None, 0))[1] for d in grid_dates]
    total_a = [nt_by_date.get(d, (0.0, None, None, 0))[2] for d in grid_dates]
    prev = 0.0
    for i, v in enumerate(cum_a):
        if v is None:
            cum_a[i] = prev
        else:
            prev = v
    # P2-2: active 标志也需对齐到网格（原来直接透传差分日网格,长度与其余序列不一致）
    active_a = [nt_by_date.get(d, (0.0, None, None, 0))[3] for d in grid_dates]
    out = {"daily": daily_a, "cum": cum_a, "total": total_a, "active": active_a}
    if "low" in nt_est and "high" in nt_est:
        band = dict(zip(nt_est["dates"], zip(nt_est["low"], nt_est["high"])))
        out["low"] = [band.get(d, (0.0, 0.0))[0] for d in grid_dates]
        out["high"] = [band.get(d, (0.0, 0.0))[1] for d in grid_dates]
    return out


def pick_card_value(daily: list, dates: list[str], last_active: str | None) -> tuple[float | None, str]:
    """卡片显示口径：当日非活跃日时展示最近活跃日估算（标日期）,避免误导性 +0 亿。

    参数 daily/dates 为网格对齐后的序列,last_active 来自估算汇总字段。
    返回 (显示值, 标签)。"""
    last = daily[-1] if daily else None
    if (last or 0) == 0 and last_active:
        d_idx = {d: i for i, d in enumerate(dates)}
        ai = d_idx.get(last_active)
        if ai is not None:
            return daily[ai], f"最近活跃日 {last_active}"
    return last, "当日"
