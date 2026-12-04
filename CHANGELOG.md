# CHANGELOG

## v2.28 (2026-12-04) — 第三轮终审修复（自主循环第 2 轮）

> 219 用例通过（208→219）。**方法论**：做完遗留低危项后再跑一轮三技能审计，
> 又抓出 11 个新问题（两份终审报告），其中 1 个是我本轮引入的前端 bug、1 个是假测试掩盖真 bug。

### 遗留低危项（L11-L14 / M4 / M15）
- **M4** θ>1 不再截成 1.0（真实库 2025Q1 θ=1.211 被压成 1.0,系统性抬高其余区间权重）;
  clamp 上限放宽到 1.5,保留合法语义「国家队增持超总增量、同期他人净赎回」。
- **M15** 回撤证据 0→0.6 阶跃改连续映射（-2% 起坡、-5% 满分,中间线性）,
  与量能证据的连续斜坡同构。起坡点提为 `REFINED_DD_START`。
- **L11** 图注数字从常量插值（原同文件两处区间档位不一致：图注「1 期 40%」vs 判定表「0/1期 40%」）。
- **L12** dataZoom 百分比改按实际日期数动态反算（原写死 93%,隐含 ~1500 日期假设）。
- **L13** 海外仪表接入（原 kospi200/ndx 都不在 INDEX_CODES,永远为空的死路径）。
- **L14** CD.nt.low/high 全量数组移除（前端零使用,纯 payload 膨胀）。

### 终审发现并修复（11 项）
**算法与报告层终审**
1. **setMargin 引用未定义变量 `r`**（本轮 L12 引入）→ 点击融资窗口按钮抛 ReferenceError,
   只高亮不缩放。改 `btn.getAttribute('data-margin')` + 删死变量 MARGIN_ZOOM。
2. **REFINED_DD_TRIGGER 成死常量**：M15 后算法不再用它,图注仍写「回撤≥3%」且测试锁死错误文案。
   图注改「自 2% 起坡、5% 满分（连续映射）」。
3. **M4 后 theta 契约未同步**：report.py 注释仍写 [0.2,1.0]、图注写「全归因 100%」,
   θ>1 时区间实际可超总净申购。补说明 + 测试覆盖 θ_active=1.2。
4. **clamp 上限死分支**：`hi = min(hi, MAX) if hi < CLAMP[1] else MAX` 条件恒假。
5. **重复测试类**：TestDrawdownEvidenceContinuity / TestThetaAboveOne 各定义两次（后者覆盖前者）。
6. **策略数字常量化遗漏**：publish_xhs 文案仍硬编码 0.55/0.45/40%,扩展测试扫描范围。

**数据层与 CI 终审**
7. **usNDX 只有 1 根 K 线**（腾讯对美股指数不返回历史）→ 海外仪表仍是死路径,
   且 `fetch_log` 把「非空即成功」记为 ok=1（假成功日志）。改用 **usQQQ.OQ**（QQQ ETF,
   纳指100 代理,实测 1376 行完整历史）。
8. **测试用非法日期伪造数据**：`2026-11-{i+1}` 造出 11-31~11-40,SQLite 不校验,
   恰好越过 30 行门槛 → 掩盖问题 7。改合法连续日期 + 负向用例（1 行必须隐藏）。
9. **`_parse_kline_rows` 缺 TypeError 防护**：美股区间行第 7 列是 dict（分红元数据）,
   `float(dict)` 抛异常击穿整条回填链。非标量视作 amount 缺失 + 加入 except。
10. **M15 测试是同源断言假测试**：在测试里重写公式、写死 start=-2.0,不调用生产代码。
    改为调用 `estimate_nt_series_refined` 断言真实 score 单调。
11. **死 import** `REFINED_DD_TRIGGER`（report_html）。

### neat-freak 清理
- README 调度描述「工作日盘后」→「周一至周六 19:15（周六兜底 T+1 披露）」,与 cron 一致。
- CHANGELOG 历史用例数（121/146）属版本叙事,保留不改。
- worktree 无残留文件,gitignore 已含 data/ 与 *.db-shm。

### 验证
219 passed + 1 skipped;CLI 全链路通过;usQQQ.OQ 实测 1376 行历史;
终审 11 项逐条核对修复标记;线上部署与站点验证见交付记录。

## v2.27 (2026-12-04) — 第二轮审计全量修复（H1-H4 / N-1~N-22 / M1-M16）

> 依据第二轮三技能审计（project-audit + software-improvement + neat-freak）。
> 207 用例通过（167→207,+40）。**重点：验证运行态日志而非只看代码**——
> 首轮 v2.25 的 DB 校验与 summary 因 YAML heredoc 缩进从未执行,本轮同样方法论。

### 高危（数据正确性）
- **H1** `invalid_delta` 整行剔除导致**次日差分被连带丢弃**（`code in prev_map` 失败）,
  每有一个折算/噪声日少算 2 天流量。改为 `by_date` 保留全量 + 按 reason 判定：
  折算日次日差分有效（前后同为折算后口径）、噪声日次日丢弃。
- **H2** p90 不可估（样本<60日）时 `q_evidence=0.5` 恰好使 score=0.55=阈值 → `<` 不成立
  → 0.01 亿申购被按 θ=0.753 归因。改为量级证据缺失即不参与命中。
- **H3** 头条 `combined_core_description` 漏过滤 `invalid_delta`（全项目唯一）;
  且仅过滤行不够（窗口首尾仍跨折算,实测仍 +100%）→ 改为剔除窗口内受影响的标的。
- **H4** `report_html:428` 裸 `nt_cum_last` + `:385` 裸 `chg5d` 在空数据时抛 TypeError。
- **N-6** `fetch_margin_sse` 的 `row["信用交易日期"]` 无列校验 → akshare 改列名即整链崩溃。
- **N-7** `szse_shares` 日期未归一化 → 脏日期写入致深市 6 只 ETF 份额静默丢失、
  `MAX(date)` 字符串比较跳到未来。新增 `norm_date()`（含非法日期严格校验）。

### CI / 部署
- **N-1** wretry 内嵌 `deploy-pages@v4` 是唯一浮动 tag（dependabot 对 `with.action`
  字符串不可见）→ 钉 SHA 并升 v5.0.1,与 pages.yml 对齐。
- **N-2** `permissions` 补 `actions: read`（artifact 轮询所需）。
- **N-13** `git show > file || warn` 留 0 字节文件并被持久化 → 告警永久失效 + 飞书状态丢失;
  改为临时文件 + `-s` 判非空。
- **N-14** run summary 拆独立 step + `always()`（失败也写）+ 去 `|| true` + 含 fetch_log 健康度。
- **N-16/17/18** test.yml 加 concurrency + actionlint 门禁;dependabot 加 groups/上限;
  token 不再写入 `.git/config`。
- **N-15** 修正 R4 注释事实错误（默认 `run:` 是 `bash -e`,无 pipefail）。

### 口径诚实
- **M2** θ 标定异常不再静默吞掉（会退化为全归因上界 1.0 且无日志）,改为告警 + `theta_calibrated` 标志。
- **M3** 0 期锚点不再误报「单期」,改为「未标定（按全归因上界计）」。
- **M5** 「窗口累计」明确定义为全历史（含起止日）,避免与图1 近半年视图混淆。
- **M9/M11** 护盘阈值与长假间隔阈值集中到 config（`DIRECTION_PROTECT_DROP_PCT`/
  `CONF_HIGH_LIGHT_COUNT`/`MAX_SHARE_GAP_DAYS`）;原 10 天阈值会误杀春节/国庆后首日。
- **N-11** 份额是唯一信号源 → 硬门禁（份额全灭即阻断推送）;融资降级为灰灯不阻断。

### 架构与工程
- **N-8** `daily_incremental` 的 K 线改为真增量（原每日全量重拉 2020 至今 29 标的 ≈116 请求）。
- **N-9** `http_get_json` 对齐 `_retry_call`：jitter、确定性错误不重试、失败有告警。
- **N-10** `log_fetch` 的 commit 可选 + 「成功」日志移到 `repair_existing` 之后。
- **N-12** schema 迁移骨架（`_MIGRATIONS` 按版本执行 ALTER,非数字版本号降级处理）。
- **N-21/N-22** 补 `Pillow`（截图脚本必需,原缺失）、钉 `pandas==3.1.1`、新增 `requirements-dev.txt`;
  gitignore 补 `data/`（含 token 落盘风险）。
- **L3/L6** 删零引用死代码（`LOG_PATH`/`ALL_CODES`/report.py 未用 import 与重复常量）。
- **M1** 结构轮动窗口门槛改 `w+1`（原 `min(w+1,30)` 让 60/120/250 全退化为 30 日）。

### 测试
- **M16/L10** 测试夹具 p90 退化修正 + 断言改为定位跳变日（原所有 `[-1]` 测的都是常态日）;
  区间保留 2 位小数防小流量日宽度塌成 0。
- **N-19** 新增 `test_coverage_gaps.py`（36 用例）：upsert_* 幂等与列保留契约、
  L1/L2/L3 灯位边界、MAD 异常、resonance 边界、push 状态机翻转/失败不落盘、
  http 重试语义、K 线增量。
- **N-20** 三处假断言纠偏（变异测试验证）：`test_all_prior_invalid_returns_none`
  名实矛盾、`test_latest_delta_uses_valid_rows` 断言与被测逻辑无关、
  `test_stale_calendar_self_heals` 自愈被 mock 掉（改为真实自愈 + 份额断言 + patch 时间）。
- **M12** `publish_xhs` JSON-RPC error 不再误判已登录,发布失败非零退出。

### 验证
207 passed + 1 skipped;CLI 全链路（report/calibrate/backtest/events）通过;
N-20b/N-20c 经变异测试验证（删过滤/还原原 bug → 测试必须失败）。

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
