# -*- coding: utf-8 -*-
"""R7（2026-12-03 审计）：ETF_POOL 跟踪指数代码有效性守护。

背景：512880 证券 ETF 的 index 曾误配 `sh399975`，腾讯行情接口对 sh399975
返回空 K 线（实测 2026-12-03），导致该标的 L3「指数回撤」灯恒灰；正确为
`sz399975`（证券公司指数属深证系列）。本测试用可离线运行的静态规则守护，
避免网络依赖导致 CI 抖动。
"""
import re

from core.config import ETF_POOL, INDEX_CODES

# 腾讯行情代码规范：前缀 sh/sz + 6 位数字
_CODE_RE = re.compile(r"^(sh|sz)\d{6}$")


class TestIndexCodeFormat:
    """所有 index 代码格式合法。"""

    def test_all_index_codes_well_formed(self):
        bad = [(c, v["index"]) for c, v in ETF_POOL.items()
               if not _CODE_RE.fullmatch(v["index"])]
        assert not bad, f"指数代码格式非法: {bad}"

    def test_index_codes_derived_from_pool(self):
        """INDEX_CODES 覆盖所有 ETF 跟踪指数 + 上证背景 + 海外背景（usQQQ.OQ = 纳指100代理）。"""
        # L13：usNDX 由海外快照仪表使用,腾讯接口实测可取（2026-12-04）
        expected = {v["index"] for v in ETF_POOL.values()} | {"sh000001", "usQQQ.OQ"}
        assert expected == set(INDEX_CODES)

    def test_overseas_index_available(self):
        """L13 终审：海外仪表必须用能返回完整历史的 usQQQ.OQ。

        usNDX 实测只有 1 根 K 线（腾讯对美股指数不返回历史）,不可用。
        """
        assert "usQQQ.OQ" in INDEX_CODES
        assert "usNDX" not in INDEX_CODES, "usNDX 只有 1 行历史,不得作为仪表数据源"
        assert "kospi200" not in INDEX_CODES and "ndx" not in INDEX_CODES


class TestShenzhenSeriesPrefix:
    """399xxx 系列为深证指数，必须以 sz 开头（R7 根因）。"""

    def test_399_series_must_be_sz(self):
        bad = [(c, v["index"]) for c, v in ETF_POOL.items()
               if v["index"][2:].startswith("399") and not v["index"].startswith("sz")]
        assert not bad, f"399 系列指数误用 sh 前缀: {bad}"

    def test_512880_securities_index(self):
        """回归：证券 ETF 512880 必须跟踪 sz399975（非 sh399975）。"""
        assert ETF_POOL["512880"]["index"] == "sz399975"
