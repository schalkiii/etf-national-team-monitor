# 审计报告 — etf-national-team-monitor（2026-12-03）

> **性质**：只读审计的产物，不修改任何代码。执行阶段按 `software-improvement` 纪律逐条实施。
> **基准**：本地 HEAD `c4fc003`（= 开发者本地 origin/main 引用）；远端 main 已到 `9d7346d`（仅多一个 site 快照 commit，代码文件一致）。
> **事实来源**：51 个 tracked 文件全量枚举 + 6328 行 Python 通读（经 git 通道读明文，规避 TSD）+ 测试基线 `128 passed` + 腾讯行情接口实测 + `gh api` 最近 12 次 workflow + 线上 Pages 抓取。
> **已排除**：v2.24/v2.25 已修项（四证判定、连续 θ、区间同源 `CD.nt.card`、日历增量保留、飞书 T+1、DB 快照 WAL、部署补偿标记、wretry 钉 SHA）不重复登记。

---

## 一、现状描述

- **规模**：51 个 tracked 文件，Python 27 文件 / 约 6328 行。分层 `fetch/`(5) → `store/`(2) → `core/`(13) → `cli.py` 组装 + `scripts/`(4) 运维发布 + `tests/`(14) + `.github/workflows/`(3)。
- **测试**：14 个测试文件 / 128 用例，基线 `19.46s` 全绿。覆盖信号引擎、回填幂等、θ 标定、refined 判定、P0/P1 回归。
- **文档**：README（读者向）、AGENTS.md（协作纪律）、PUBLISHING.md（发布手册）、CHANGELOG.md、旧审计报告 1 份。
- **CI/CD**：三 workflow —— `daily-update.yml`（定时采集→报告→Pages 部署→DB 快照回推）、`pages.yml`（手动兜底）、`test.yml`（push/PR 跑 pytest）。
- **运行态**：线上 Pages HTTP 200，数据至 2026-12-02（T+1 份额口径），`deployed_site.sha1` 与远端 main/线上三者一致；最近 12 次 workflow 全 success。
- **整体水平**：纪律执行严格（口径诚实、只降不升、份额读侧过滤、密钥环境变量均有代码落实），测试文化好。v2.25 的 P0/P1/P2 修复经复核确已落地。**本轮新发现 1 个确定的配置错误、1 组文档/文案 stale、1 个 CI 数据持久化盲区，以及多处覆盖与打磨项。**

---

## 二、问题清单

> 每项含位置 / 描述 / 严重程度 / 影响范围。编号 R 对应第三节改进建议。

### 维度 1 · 文档一致性

| # | 位置 | 描述 | 严重 | 影响范围 |
|---|---|---|---|---|
| D1 | `AGENTS.md:68`、`core/nt_estimate.py:184`、`core/report_html.py:571` | 区间口径写死 `[0.60,1.00]` / "给 60%~100% 区间"，但 v2.25 已改 `interval_low_coeff()` 自适应（0/1期 0.40、2期 0.50、≥3期 0.60）；`report_html.py:436` 图注已是新口径，同一页面两种说法 | 中 | 维护者按旧文档改口径会破坏 P1-5；同页用户读到矛盾说明 |
| D2 | `core/calibration.py:8,154` | docstring/note 称 θ "夹在 [0,1]，不允许 >1 外推"，但代码对 `raw>1`/`raw<0` 均判 `valid=True`（README:36 才是正确口径 θ>1=他人净赎回） | 中 | `cli.py calibrate` 输出注解自相矛盾，可能误导人工删合法锚点 |
| D3 | `core/report.py:319-320` | 注释称 θ 契约 `[0.5,1.0]`，实际 `THETA_ACTIVE_CLAMP=(0.2,1.0)`，测试已按 `[0.2,1.0]` 断言 | 中 | 契约文档失真，下游误当不变量 |
| D4 | `scripts/publish_xhs.py:75-100` | 小红书文案仍取 `nt["theta"]`/`n_buy`/`n_sell`，写"总净申购量级进入历史 P90 分位""θ=…（核心宽基锚点标定）"，未用 `cd["nt"]["card"]`，README 声称"文案同步 refined"实为漏网 | 中 | 对外发布内容与报告/飞书口径矛盾（无区间、θ 语义错误） |
| D5 | `AGENTS.md` 验收命令段 | 写"121 用例"，实际 128 用例（本轮实测） | 低 | 基线读数过时 |

### 维度 2 · 文档缺漏

| # | 位置 | 描述 | 严重 | 影响范围 |
|---|---|---|---|---|
| D6 | `PUBLISHING.md` | 交叉引用"README『发布方法学补遗』"，README 无此章节（死引用） | 低 | 维护者按引用找不到内容 |
| D7 | `core/nt_estimate.py` refined docstring | `n_anchor_periods` 参数语义未写入参数说明；0.40/0.50/0.60 系数散落函数体而非头部常量区 | 低 | 纯函数契约不完整，与 AGENTS "阈值集中在头部"冲突 |

### 维度 3 · 架构优化点

| # | 位置 | 描述 | 严重 | 影响范围 |
|---|---|---|---|---|
| A1 | `core/report_html.py:70,79-90` | P0-2 只删了推送反向解析，渲染层仍二次调用 `pick_card_value()` 重算中枢，再从 `nt.card` 取区间/θ，并留一条旧 CD 回退路径。同一卡片值存在 3 条来源 | 中 | card 与外部 cd 不一致时，中枢/区间再次不同源——P0-2 未彻底闭环 |
| A2 | `core/report.py:257-262` | `theta_by_period[period] = v`，key 为 `"t0~t1"`；多标的同报告期后者覆盖前者。当前仅 510300 多期故未暴露 | 中 | 补第二个多期锚点后 θ_active/期数静默变小，连带改变区间下限档位 |
| A3 | `core/config.py:88-90`、`core/splits.py:145-149`、`core/models.py:54-61`、`core/signal_engine.py:167` | `CONF_DEMOTE_ON_DIVERGENCE`/`EXHAUSTION_YI`/`MIN_ANCHOR_GAPS`/`valid_flow_join_sql`/`HolderAnchor` 全为零引用死配置；signal_engine 用硬编码 `300` 而非 config 常量 | 中 | "假旋钮"：改 config 不生效，阈值真相分散 |
| A4 | `fetch/collector.py`、`fetch/calendar.py` | AGENTS 声明"fetch/ 只做请求与解析"，但 collector 直接执行 INSERT/UPDATE、调 `core.splits.repair_existing`/`seed_anchors`，calendar 直接写库 | 中 | 口径变更改动点分散，数据层单测边界模糊 |
| A5 | `AGENTS.md:27`、`core/config.py:3` | "core/ 纯函数""全部可调常量收敛于此"与实际不符（calibration/backtest/report/push 有 IO，阈值散落多模块） | 低 | 对新贡献者产生架构误导 |

### 维度 4 · 代码写法

| # | 位置 | 描述 | 严重 | 影响范围 |
|---|---|---|---|---|
| C-1 | `core/config.py:38` | **实测确认**：证券公司 ETF `512880` 的 `index="sh399975"` 腾讯接口返回空 K 线；正确为 `sz399975`（实测有完整日线） | **高** | `analysis.py` 该标的 L3 指数回撤灯恒灰；`INDEX_CODES` 纳入无效代码，采集白跑 |
| C-2 | `core/nt_estimate.py:225` | refined 中 `idx_prev = sorted_dates[di]`——用**差分日网格**索引取**披露日网格**日期。legacy 因 `date_series=sorted_dates[1:]` 恰好正确；refined 的 `date_series` 是各标的差分日并集，缺日时 `sorted_dates[di]` ≠ d1 前一交易日 | 中 | `idx_chg` 算错 → 活跃日买卖判定偏移（当前 CORE 标的日对齐故未暴露） |
| C-3 | `scripts/daily_job.py:main()` | 先 `run_daily(con, push=True)` 再判 `blocked_all`/`_should_fail_fetch`；采集全灭或全 BLOCKED 时推送已发出 | 中 | 可能向用户推送基于陈旧数据的信号，且状态机标记已推进 |
| C-4 | `fetch/sources.py`、`fetch/margin.py` | `_retry_call` 只包住 akshare 返回 DataFrame 那一步，随后 `row["基金代码"]` 等列解析在包装外；上游改列名抛 KeyError 冒泡全链 | 中 | 单次上游 schema 调整导致 CI 中断、报告不部署 |
| C-5 | `core/push.py:76` | `if ... and (lo or hi_)` —— 当 `lo==0 and hi==0` 时假值判断丢弃区间文案 | 低 | 边界日区间全零时飞书缺文案且无日志 |
| C-6 | `core/report.py:333,338-339` | `nt_card_idx = ... else -1`，last_active 不在披露网格时 mid 取活跃日值、low/high 取序列末位 | 低 | 极端数据下"中枢与区间不同日"，正是 P0-2 想消除的错位 |
| C-7 | `core/report_html.py:95-96,395` | `daily/cum` 为空时 `nt_cum_last`/`nt_card_val` 为 None，`format(None,',.0f')` 抛 TypeError | 低 | 空库/全 BLOCKED 日报告崩溃而非优雅降级 |
| C-8 | `core/signal_engine.py:155` | `order.index(conf)` 对非"低/中/高"输入抛 ValueError | 低 | 配置污染时整批信号计算中断 |
| C-9 | `cli.py:80`、`analysis.py:6` | `reset_rows = con.total_changes` 赋值未用；`# noqa: F401` 已失效 | 低 | 可读性 |
| C-10 | `core/config.py:41` | `515790` 光伏 ETF 跟踪指数占位为 `sh000015` 红利指数（注释自认） | 低 | ext 层该标的 L3 灯用错误指数语境（不进 refined CORE） |
| C-11 | `store/db.py:connect()` | 无 `PRAGMA busy_timeout`；`SCHEMA_VERSION=1` 写入但不参与迁移（曾发生 `database is locked`） | 中 | 并发/中断重跑直接失败；schema 演进后存量库静默缺列 |
| C-12 | `store/db.py:atomic_write()` | 文件 fsync + os.replace，但父目录未 fsync | 低 | 极端掉电时 rename 可能不持久 |
| C-13 | `fetch/sources.py:_retry_call()` | 线性退避无 jitter；`except Exception` 对确定性错误（KeyError/ValueError）也重试 3 次 | 低 | 重试风暴、CI 耗时 |

### 维度 5 · 测试覆盖率缺口

| # | 位置 | 描述 | 严重 | 影响范围 |
|---|---|---|---|---|
| T1 | `core/nt_estimate.py:65 interval_low_coeff` | v2.25 核心自适应逻辑四档（None/≤1期/2期/≥3期）**零测试** | 中 | 改回固定 0.60 测试仍绿 |
| T2 | `core/push.py:52 _build_message` | P0-2 飞书区间文案同源核心**零测试**；`_save_state/_load_state` JSON 损坏兜底、`force=True`、推送失败不推进状态均未覆盖 | 中 | 状态机退化无守护 |
| T3 | `fetch/margin.py` | 全部函数零覆盖（`_norm_date`/`fetch_margin_sse`/`backfill_margin`/`fin>1e9` 换算分支） | 中 | 单位换算错误不可见 |
| T4 | `fetch/sources.py`、`fetch/calendar.py`、`fetch/collector.py` | 除 `_retry_call`/`rebuild_calendar` 外，K 线分页终止、份额 185 日分段、`rebuild_all` 编排、`daily_incremental` 集成路径均零覆盖 | 中 | 数据层回归无防线 |
| T5 | `core/signal_engine.py`、`core/calibration.py`、`core/backtest.py` | `pct_rank`/`mad_sigma`/各灯位纯函数（L1/L2/L3 分支）、θ<0 语义、事件研究、CLI `repair` 端到端零覆盖 | 中 | 大量纯函数无断言 |
| T6 | `scripts/daily_job.py:main()` | 仅 `_should_fail_fetch` 有测试；main 返回码 1/2 与 push 时序零覆盖 | 低 | C-3 问题无回归守护 |
| T7 | `core/report_html.py` 空数据边界 | `nt.card.mid=None` 渲染无测试（对应 C-7） | 低 | 见 C-7 |

### 维度 6 · 测试严谨性

| # | 位置 | 描述 | 严重 | 影响范围 |
|---|---|---|---|---|
| S1 | `tests/test_push_state.py:37-42` | `assert push_daily(force=True) is False  # 无 webhook 也是 False`——返回值可由"未配 webhook"提前返回，根本没验证"空指纹跳过推送" | 中 | P1-2 状态机退化该测试仍绿 |
| S2 | `tests/test_push_state.py:44-53` | 测试名"防御分支"，但先 INSERT 再 DELETE 后 `MAX(date)` 返回 NULL，走的是空表分支，`if not rows` 防御分支从未覆盖 | 中 | 假测试 |
| S3 | `tests/test_nt_refined.py:278-279,302-309`、`tests/test_nt_estimation.py:80-81,108-109,116-117` | `if card["mid"]:` / `if ... is None: pytest.skip` 条件包裹断言——算法退化（mid=0/θ 未标定）时关键断言被跳过仍判通过 | 中 | 核心口径回归在这些条件下空转 |
| S4 | `tests/test_nt_refined.py:191-198` | 对齐测试夹具 `low=[7,-3]`、`high=[11,-5]` 本身是 P0-1 反转非法形态，只断言填充值不断言 `low<=high` | 低 | 默认接受反转数据 |
| S5 | `tests/test_p0_repair.py:118-121` | `assert '"repair"' in src` 纯字符串静态断言 | 低 | 命令行为变化不被发现 |

### 维度 7 · 工程规范

| # | 位置 | 描述 | 严重 | 影响范围 |
|---|---|---|---|---|
| E1 | `.github/workflows/daily-update.yml:153-155` | **C1 高**：`Push DB snapshot` 用 `if: ${{ steps.daily.outcome == 'success' }}` 且全 workflow 无 `always()`。GitHub Actions 对未显式调用 status function 的 `if` 隐含 `success() &&`，故 artifact 轮询超时 / wretry 4 次败 / site push 失败等**与采集无关**的部署侧故障会连带跳过 DB 快照与 `last_signal_state.json` | **高** | 下一 run 从旧快照恢复，当日 T+1 份额/融资采集丢失、飞书状态丢失可能重复推送；deploy-pages 10 天内 3 次 5xx 非小概率 |
| E2 | 同 yml `Wait for artifact visibility` | `gh api ... --jq ... \| grep -q .`，Actions 默认 shell 带 `-o pipefail`；grep -q 命中即退可能使 gh api 收 SIGPIPE(141) → 整条 pipeline 判失败 | 中 | artifact 已可见却误判失败，触发 E1 连锁 |
| E3 | `daily-update.yml` vs `pages.yml` | 两 workflow 并发组不同（`daily-update`/`pages`）；`pages.yml` 手动触发可与 daily 同时部署，两者消费同名 artifact 互相覆盖 | 中 | 线上报告回退旧版本 / daily 假失败 |
| E4 | `.github/workflows/test.yml` | 只 `pip install pytest`，未装 `requirements.txt`；当前测试绿是因 akshare 延迟导入 | 中 | 依赖 API 变化在 CI 零防线 |
| E5 | 三 workflow | 除 wretry 已钉 SHA 外，`checkout@v4`/`setup-python@v5`/`configure-pages@v5`/`upload-pages-artifact@v3`/`deploy-pages@v4` 均为浮动 tag | 中 | 与 E5 供应链纪律不一致，上游破坏性更新无预警 |
| E6 | `.gitignore` | 只忽略 `*.db`，未忽略 `*.db-wal`/`*.db-shm`/`*.db-journal`/`.pytest_cache/`/`GOAL.md`；工作区已存在 `data_remote.db-shm`（实测头部 `%TSD-Header-###%` 加密态残留） | 中 | 工作区污染、误提交风险 |
| E7 | `requirements.txt` | 仅 `akshare>=1.14`，无上界、无 lock、pytest 未纳入 | 中 | 上游发版即可能改变生产数据口径 |
| E8 | 全 workflow | 无 job summary；`fetch_log` 健康度不写 `$GITHUB_STEP_SUMMARY`；快照 commit message 只有日期无 run ID | 低 | 失败排查靠逐步骤翻日志 |
| E9 | `scripts/snapshot_charts.py`、`snapshot_charts_kwb.py` | marker 缺失仅 `[skip]` 不失败、`serve_dir()` 改 CWD 且 shutdown 后未 `server_close()` | 低 | 发布素材静默缺图、连续调用路径错乱 |

### neat-freak 六面事实矩阵

| 事实面 | 状态 | 证据 / 说明 |
|---|---|---|
| 代码 | `verified-current` | HEAD `c4fc003`，6328 行通读；本地引用的 origin/main 落后远端 1 个 site 快照（代码文件一致） |
| 运行态 | `verified-current` | run `47066742010` 14 步全绿；线上 HTTP 200 数据至 12-02；`deployed_site.sha1` 与远端 main/线上三者一致 |
| 文档 | `pending` | D1-D7 共 7 处 stale / 死引用，待第三节 R1/R2 修复后转 `changed-and-verified` |
| 规则 | `verified-current`（带 1 处 stale） | AGENTS.md 全部命令与 `cli.py` choices 逐项一致、路径真实；仅"121 用例"读数过时（D5） |
| 记忆 | `verified-current`（只读） | 工作区记忆 `2026-12-03.md` 已记录 v2.24/v2.25、run 号、线上 12-02，与 HEAD/运行态吻合；历史 11-06→12-03 连续。本轮审计未写记忆（docs-only，且无新持久教训） |
| 工作区 | `pending` | 未跟踪 `GOAL.md`（goal 流程残留）、`data_remote.db-shm`（TSD 加密态残留，禁止读取内容）；本地 HEAD 落后远端 1 快照。**清场属破坏性动作，须用户看完汇报明确确认后才执行，本轮未删任何文件** |

---

## 三、改进建议（按 software-improvement 四类分支归类）

> 每条含：具体做法 / 涉及文件 / 验证方式 / 优先级。四类分支**不混做**——按分支分批执行，每完成一个改动点立即跑 `pytest tests/ -q` 全绿再进下一个点。

### 分支 A · 文档（docs）

**R1｜区间口径与 θ 契约同步（对应 D1/D2/D3/D5/D7）** `P1`
- 做法：`AGENTS.md:68`、`nt_estimate.py:184` docstring、`report_html.py:571` 判定表统一改为"下限随锚点期数自适应 1期40%/2期50%/≥3期60% ~ 100%"；`calibration.py:8,154` 改为与 README:36 一致的 θ 语义（θ>1 合法）；`report.py:319-320` 改 `[0.2,1.0]`；`AGENTS.md` 用例数改 128；把 0.40/0.50/0.60 提为头部常量并补 `n_anchor_periods` 参数说明。
- 文件：`AGENTS.md`, `core/nt_estimate.py`, `core/report_html.py`, `core/calibration.py`, `core/report.py`
- 验证：`git grep '0.60\|\[0.5,1.0\]\|121 用例\|给 60%' HEAD` 无旧口径命中；`pytest tests/ -q` 128 绿。

**R2｜发布文案对齐 refined（对应 D4）** `P1`
- 做法：`publish_xhs.py:build_content()` 改从 `cd["nt"]["card"]` 取 `mid/low/high/theta/date/hits`，文案写四证判定 + θ_eff + 区间；删除旧 P90 表述。
- 文件：`scripts/publish_xhs.py`, `tests/`（新增 build_content 断言）
- 验证：单测断言输出含区间且不含"总净申购量级进入历史 P90"。

**R3｜死引用与工作区 hygiene（对应 D6/E6）** `P2`
- 做法：`PUBLISHING.md` 删失效交叉引用或补 README 章节；`.gitignore` 追加 `*.db-wal`, `*.db-shm`, `*.db-journal`, `.pytest_cache/`, `GOAL.md`。
- 文件：`PUBLISHING.md`, `.gitignore`
- 验证：`git status --porcelain -uall` 不含残留文件。

### 分支 B · 架构（architecture）

**R4｜CI 数据持久化与部署隔离（对应 E1/E2/E3）** `P0`
- 做法：`Push DB snapshot` 条件改 `if: ${{ always() && steps.daily.outcome == 'success' }}`（隔离部署侧失败）；artifact 轮询去掉 `| grep -q`，改 `ids=$(gh api ...)`; `[ -n "$ids" ]`；两 workflow 共用 `concurrency.group: "pages-deploy"` 且 `cancel-in-progress: false`。
- 文件：`.github/workflows/daily-update.yml`, `.github/workflows/pages.yml`
- 验证：故障注入（临时令 deploy 必失败）后 `data-snapshot` 分支 commit 仍前进；actionlint / 手动 dispatch 复现。

**R5｜θ 汇总 key 与卡片单一来源（对应 A1/A2）** `P1`
- 做法：`theta_by_period[(code, period)]` 或改 list 汇总并明确 `estimate_theta_active` 计数语义；`report_html.py` 删除 `pick_card_value` 二次调用，直接消费 `cd["nt"]["card"]["mid"/"label"]`，旧 CD 回退路径从 `nt["hits"]` 取该日 θ（禁止跨源混用）。
- 文件：`core/report.py`, `core/report_html.py`, `tests/test_nt_refined.py`
- 验证：构造两 code 同报告期锚点断言期数计入两者；断言 HTML 中枢/区间同 card 同源。

**R6｜fetch 职责回归与配置真源（对应 A3/A4/A5/C-11）** `P2`
- 做法：`upsert_klines/upsert_shares/upsert_calendar` 下沉 `store/db.py`，fetch 只返回解析结果，`rebuild_all/daily_incremental` 编排移 `cli.py` 或新 `core/pipeline.py`；signal_engine 引用 config 常量（300/±1.0）或删死配置；`connect()` 加 `PRAGMA busy_timeout=30000`，`init_db()` 按 `SCHEMA_VERSION` 执行 ALTER；AGENTS 分层描述改为"nt_estimate/signal_engine 为纯函数，其余为编排/IO 层"。
- 文件：`fetch/collector.py`, `fetch/calendar.py`, `store/db.py`, `core/signal_engine.py`, `core/config.py`, `cli.py`, `AGENTS.md`
- 验证：静态守护测试（fetch/ 不得出现 `con.execute("INSERT`）；两连接并发写不抛 locked；构造缺列旧库自动补齐。

### 分支 C · 代码质量（code-quality）

**R7｜实测确认的指数代码错误（对应 C-1，P0 数据正确性）** `P0`
- 做法：`core/config.py:38` `"sh399975"` → `"sz399975"`；给 `ETF_POOL[*]["index"]` 加启动自检（同一代码在 `index_daily` 或腾讯接口可取到非空 K 线）。
- 文件：`core/config.py`, `core/analysis.py`, `tests/`（新增指数代码有效性测试）
- 验证：腾讯接口 `sz399975` 返回非空（本轮已实测）；生产库回填后 512880 的 L3 灯不再恒灰。

**R8｜差分日索引与边界防御（对应 C-2/C-3/C-4/C-5/C-6/C-7/C-8/C-12/C-13）** `P1`
- 做法：refined `idx_prev` 改用 `date_series[di-1]`（对齐差分网格）；`daily_job.py` 先判 `inc` 失败再 `run_daily(push=False)`；份额解析纳入 `_retry_call` 或加列存在性校验 + 降级；push 假值判断改显式 `not (lo==0 and hi==0)`；card 索引缺失时整条置 None 而非 -1；渲染前 `or 0`；`apply_confidence_rules` 加非法输入兜底；`atomic_write` 补目录 fsync；重试仅对网络异常 + jitter。
- 文件：`core/nt_estimate.py`, `scripts/daily_job.py`, `fetch/sources.py`, `fetch/margin.py`, `core/push.py`, `core/report.py`, `core/report_html.py`, `core/signal_engine.py`, `store/db.py`
- 验证：构造缺日差分序列断言 `idx_chg` 正确；上游缺列 mock 断言降级不抛；空库渲染不崩。

### 分支 D · 测试（testing）

**R9｜核心逻辑零覆盖补齐（对应 T1/T2/T3/T4/T5/T6/T7）** `P1`
- 做法：新增参数化测试覆盖 `interval_low_coeff` 四档、`_build_message` 同源文案（mock urlopen + 临时 state）、`fetch/margin.py` 全函数、`fetch/sources.py` 解析降级、`signal_engine` 各灯位纯函数、`daily_job.main` 返回码与 push 时序、空数据渲染。
- 文件：`tests/test_nt_estimate.py`, `tests/test_push_state.py`, `tests/test_fetch_retry.py`, `tests/`（新增 test_margin.py / test_signal_lights.py / test_daily_job.py）
- 验证：删掉自适应改回固定 0.60 后测试必须失败；`pytest tests/ -q` 全绿。

**R10｜假测试纠偏（对应 S1-S5）** `P1`
- 做法：`test_push_state` 两条用 monkeypatch webhook + mock urlopen 断言"未发起 HTTP"而非返回值；构造真防御分支（MAX 有值但无行）；条件包裹断言改夹具保证前置成立（否则 `pytest.fail`）；对齐夹具改合法顺序并断言 `low<=high`；`"repair" in src` 改 subprocess/CLI 端到端。
- 文件：`tests/test_push_state.py`, `tests/test_nt_refined.py`, `tests/test_nt_estimation.py`, `tests/test_p0_repair.py`
- 验证：把对应防御分支加 `raise` 后测试必须失败（变异测试）。

**R11｜CI 静态门禁（对应 E4/E5/E8）** `P2`
- 做法：`test.yml` 改 `pip install -r requirements.txt pytest`；三 workflow action 全钉 SHA（含 `checkout`/`setup-python` 等）并加 dependabot；daily 步骤输出 `inc`/份额行数/最新日期到 `$GITHUB_STEP_SUMMARY`，快照 commit message 带 run ID；加 actionlint job。
- 文件：`.github/workflows/test.yml`, `.github/workflows/daily-update.yml`, `.github/workflows/pages.yml`, `.github/dependabot.yml`（新增）
- 验证：干净 venv 按 CI 步骤可导入 akshare；`git grep '@v[0-9]' .github/workflows` 为空；run summary 含数据摘要。

---

## 四、优先级与并行性

> 三条 `P0` 为第一批；`P1` 第二批；`P2` 第三批。`可并行` 已按 `affected_files` 求交确认互斥；同一文件出现在多组的项已合并到同一组或标 `需串行`。**提交与 push 由主 Agent 串行化**，各并行实例在独立 git 分支工作。

| 优先级 | 建议 | 分支 | 并行性 | affected_files |
|---|---|---|---|---|
| **P0** | R4 CI 数据持久化 | 架构 | 可并行（组α） | `.github/workflows/daily-update.yml`, `.github/workflows/pages.yml` |
| **P0** | R7 指数代码错误 | 代码质量 | 可并行（组β） | `core/config.py`, `core/analysis.py`, `tests/test_index_codes.py`(新) |
| P1 | R1 文档口径同步 | 文档 | 可并行（组γ） | `AGENTS.md`, `core/nt_estimate.py`, `core/report_html.py`, `core/calibration.py`, `core/report.py` |
| P1 | R2 发布文案对齐 | 文档 | 可并行（组δ） | `scripts/publish_xhs.py`, `tests/test_publish_content.py`(新) |
| P1 | R5 θ 汇总/卡片同源 | 架构 | **需串行**（与组γ共享 `nt_estimate.py`/`report_html.py`/`report.py`，须并入组γ一次改完） | `core/report.py`, `core/report_html.py`, `tests/test_nt_refined.py` |
| P1 | R8 边界防御 | 代码质量 | **需串行**（与组γ/组β共享多文件，须并入对应组） | `core/nt_estimate.py`, `scripts/daily_job.py`, `fetch/sources.py`, `core/push.py`, `core/report.py`, `core/report_html.py`, `core/signal_engine.py`, `store/db.py` |
| P1 | R9 测试补齐 | 测试 | 可并行（组ε） | `tests/test_nt_estimate.py`, `tests/test_push_state.py`, `tests/test_fetch_retry.py`, `tests/`(新文件) |
| P1 | R10 假测试纠偏 | 测试 | 可并行（组ε，文件与 R9 部分重叠→并入组ε串行执行） | `tests/test_push_state.py`, `tests/test_nt_refined.py`, `tests/test_nt_estimation.py`, `tests/test_p0_repair.py` |
| P2 | R3 hygiene | 文档 | 可并行（组ζ） | `PUBLISHING.md`, `.gitignore` |
| P2 | R6 fetch 职责/配置真源 | 架构 | 可并行（组η） | `fetch/collector.py`, `fetch/calendar.py`, `store/db.py`, `core/signal_engine.py`, `core/config.py`, `cli.py`, `AGENTS.md` |
| P2 | R11 CI 静态门禁 | 测试 | 可并行（组θ，与 R4 共享 workflow 文件→R4 完成后再动） | `.github/workflows/*.yml`, `.github/dependabot.yml` |

**串行依赖说明**：
- R5/R8 与 R1 共享 `core/` 三文件 → 合并为"文档+算法"单一 lane 一次改完，避免并行写冲突。
- R11 与 R4 共享 workflow 文件 → R4 落地后再执行 R11。
- R9 与 R10 同属 `tests/` → 同 lane 串行。
- 每完成一条建议立即 `python -m pytest tests/ -q`，全绿再进下一条；最后跑 `python cli.py rebuild && report && calibrate && backtest && events` 全链路 + 文档同步 + 打 tag 推送。

**建议执行顺序**：R4 → R7 → R1+R5+R8（合并 lane）→ R2 → R9+R10 → R6 → R3 → R11。

---

## 自检（三个技能）

- **project-audit**：七维度均有结论（含"未发现"项）；每条问题四项齐全；每条建议配做法/文件/验证；每条标优先级与并行性并列 `affected_files`。✅
- **software-improvement**：四类分支归类且明确"不混做"；改动纪律（最小改动/逐点验证/注释同步）写入第三节前言；并行隔离与提交串行化写入第四节。✅
- **neat-freak**：六面矩阵逐面标状态；文档面 `pending` 如实标注；记忆面只读未写；工作区残留列 `pending` 并明确"须用户确认后清场，本轮未删任何文件"；未把最初任务误当清场授权。✅

> **给执行 Agent 的话**：本报告只诊断不动手。按第四节顺序逐条实施，改动前先确认测试基线全绿（本轮基准 128 passed），每点改完立即回归；涉及口径/数据契约变化先向用户出方案确认。工作区两处残留（`GOAL.md`、`data_remote.db-shm`）保持原样，等用户明确确认后再清理。
