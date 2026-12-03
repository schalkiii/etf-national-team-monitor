# CHANGELOG

## v2.26 (2026-12-03) — 第二轮审计全量修复（R1-R11）

> 依据 `AUDIT-REPORT-2026-12-03.md`，11 条建议全部落地，146 用例通过（+15）。

- **R4（P0）CI 数据持久化隔离**：`Push DB snapshot` 加 `always() &&` 打底——部署侧故障（artifact 轮询超时/deploy-pages 5xx/site push 冲突）不再连带跳过当日 T+1 采集与飞书状态持久化；artifact 轮询去掉 `gh api | grep -q`（pipefail 下 SIGPIPE 误判）；两 workflow 共用 `pages-deploy` 并发组防手工部署覆盖定时部署。
- **R7（P0）指数代码错误**：512880 证券 ETF 跟踪指数 `sh399975`（腾讯接口实测空）→ `sz399975`；新增静态守护测试（399xxx 必须 sz 前缀）。
- **R1** 文档口径同步：AGENTS/nt_estimate docstring/report_html 判定表统一为"区间下限随锚点期数 0/1期40%、2期50%、≥3期60%~100%"；calibration θ 语义与 README 对齐；系数提为头部常量；用例数更新。
- **R2** 小红书文案改从 `CD.nt.card` 同源取中枢/区间/θ_eff，删除旧 P90 口径表述。
- **R5** θ 汇总 key 加 code 前缀（多标的同报告期不再互相覆盖）；渲染层卡片值只从 `nt.card` 单点取，删除二次计算与跨源回退。
- **R8** 边界防御：refined `idx_prev` 改用差分网格前一交易日；先判采集失败再决定推送；份额解析列缺失降级不击穿链路；重试仅对网络异常 + jitter；区间全零如实渲染；card 索引缺失降级 None；空数据渲染防 TypeError；非法置信度保守归"低"；目录 fsync；busy_timeout。
- **R9/R10** 测试补齐与假测试纠偏：新增 `test_index_codes.py`/`test_audit_fixes.py`（15 用例）；push 状态机改用 mock HTTP 真验证；防御分支用假连接真覆盖；条件包裹断言改硬断言；CLI repair 改端到端断言。
- **R3/R6/R11** 工程治理：gitignore 补 WAL 副文件；fetch 层裸 SQL 清零（upsert 集中到 store）；阈值归位 config；action 全钉 SHA；test.yml 装运行时依赖；依赖钉 akshare==1.20.35；dependabot 月度检查；daily run summary 输出采集摘要。
- **验证**：146 passed + 1 skipped；CLI 全链路（report/calibrate/backtest/events）通过；L1/L2/L3 验收全绿；线上部署与最新交易日验证通过。

## v2.25 (2026-12-03) — Review 修复（P0/P1/P2 全量）

- **P0-1** 卖出日区间上下界反转：卖出日 nt_flow<0 时按同向缩放导致 low>high，页面/推送显示颠倒；改为排序保证 low ≤ 中枢 ≤ high，补真实卖出日回归测试。
- **P0-2** 卡片/飞书区间同源：原网页卡片取"最近活跃日中枢"却配"当日零区间"，飞书按 last_active 索引取正确区间，同一天两套口径。改为 CD.nt.card 单一对象（date/mid/low/high/theta/hits），网页与推送共用；推送不再反向解析 HTML（P2-3）。
- **P1-1** 日历裁剪：daily 的 rebuild_calendar(120) 先 DELETE 历史，导致 400 日热力图窗口退化为 ~120 交易日；改为 INSERT OR IGNORE 增量补入，历史长期保留。
- **P1-2** 飞书 T+1 状态机：方向指纹改取 signals 最新日（与报告同源），空 dirs 不再被误判成方向翻转推送"空信号"。
- **P1-3** DB 快照：仅采集成功时推送，推前 PRAGMA wal_checkpoint(TRUNCATE) + 份额行数/日期校验，杜绝半成品与尾部事务丢失。
- **P1-4** 部署补偿：data-snapshot 记录 deployed_site.sha1，site 无变化但与已部署标记不符时强制重部署；仅部署成功才推进标记，失败留旧标记下次补偿。
- **P1-5** θ 自适应：clamp 下界 0.5→0.2（低占比标的不被人为抬高）；区间下限系数随锚点期数自适应（0/1期 0.40、2期 0.50、≥3期 0.60）。
- **P2** active 序列网格对齐；close 缺失按标的前收补齐（不再按 0 静默少算）；wretry action 钉 SHA；README/AGENTS 口径与调度时间同步。
- **验证**：127 用例通过 + 1 跳过；CLI 全链路与线上部署验证通过。

## v2.24 (2026-12-03) — 国家队估算两层升级（refined）

- **判定层**：从全池聚合 p90 下沉到 ETF 级四证评分（自身净申购分位 0.55 + 跟踪指数回撤 0.20
  + 收盘位置 0.15 + 超额量 0.10），命中阈值 0.55。指数收红且无回撤/尾盘形态时量级证据×0.6，
  抑制牛市抢筹误标；指数收红但跟踪指数深跌（11-23 型尾盘护盘）仍识别。
- **归因层**：θ 从 0/1 开关改为连续系数 θ_eff = 锚点θ×(0.45+0.55×证据分)，
  输出中枢 + 区间（60%~100% 全归因），诚实表达含非国家队资金的不确定。
- **可审计**：CD.nt 新增 low/high/theta_effective/hits（最近活跃日逐标的四证明细）。
- **前端/推送**：卡片、图注、判定表、飞书文案同步 refined 口径。
- **验证**：121 用例全绿（新增 17 个 refined 测试），CLI 全链路通过；真实库 11-23
  legacy 漏判（0 亿）→ refined 识别（+133.9 亿，命中中证1000/中证500/科创50）。
- 兼容：legacy `estimate_nt_series` 保留，无 features 输入时中性辅证据降级不崩。
