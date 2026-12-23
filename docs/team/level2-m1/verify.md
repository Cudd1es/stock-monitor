# Level 2 M1 验收报告

- 仓库：`stock-monitor`（分支 `Cudd1es/level2-market-microstructure-analysis`，基线提交 `b898d70`）
- 验收人：agy（QA）
- 日期：2026-12-23
- 依据文档：`docs/superpowers/plans/2026-12-23-level2-m1.md`、`docs/level2/m0/04-architecture.md`（第 9、10 节）、`docs/level2/m1.md`
- 运行环境：conda 环境 `stock`（Python 3.12.12，pytest 9.1.1）

## 总体结论

**验收通过（0 条阻塞问题，3 条建议项）。**

- 全量回归测试 `318 passed`（原有测试 `227 passed`，新增 `level2` 测试 `91 passed`），无现有 `.py` 文件或 `requirements.txt` 被修改。
- M1 验收清单全部 12 项均已逐条核对测试代码并实测通过。
- 手工端到端检查（CLI 录制与回放、禁用时返回码 2、`git check-ignore`、`settings.load_settings` 兼容性）全部通过；手工回放 CLI 时发现一处日志使用墙钟导致误报 `status=stale` 的非阻塞问题（见下方建议项 #1）。

---

## 一、M1 验收表逐条验证

| 编号 | 验收项 | 结论 | 执行命令与关键输出 | 测试核查说明 |
|---|---|---|---|---|
| 1 | 模拟数据源固定 seed 可复现 | 通过 | `conda run -n stock python -m pytest -q tests/level2/test_l2_mock.py -k test_same_seed_same_events`<br>输出：`1 passed, 8 deselected in 0.03s` | 已读 `tests/level2/test_l2_mock.py:29-35`：同 seed（1）两次 `event_to_dict` 序列完全一致，不同 seed（2）不一致，事件总数等于 `n_events + len(SYMBOLS)`。 |
| 2 | 快照 + 增量与独立计算的盘口逐档一致 | 通过 | `conda run -n stock python -m pytest -q tests/level2/test_l2_book.py -k test_matches_independent_reference`<br>输出：`1 passed, 9 deselected in 0.01s`<br>`conda run -n stock python -m pytest -q tests/level2/test_l2_mock.py -k test_feeding_tracker_matches_ground_truth`<br>输出：`1 passed, 8 deselected in 0.03s` | 已读 `test_l2_book.py:82-99`（200 条随机增量对比独立 `Decimal -> size` 字典逐档排序一致）与 `test_l2_mock.py:52-59`（500 条模拟事件喂入 `BookTracker` 后与 `request_snapshot` 真值 `state_key()` 一致且 `gaps == 0`）。 |
| 3 | 序号缺口、重复、过期 epoch、交叉盘口被检出并计数；缺口触发重同步 | 通过 | `conda run -n stock python -m pytest -q tests/level2/test_l2_book.py tests/level2/test_l2_sequencer.py tests/level2/test_l2_tracker.py tests/level2/test_l2_mock.py`<br>输出：`42 passed in 0.08s` | 已读对应测试：缺档删除（`test_l2_book.py:39-44`）、锁定/交叉盘口（`test_l2_book.py:65-69`）、重复与过期 epoch 丢弃（`test_l2_sequencer.py:31-36, 124-128`）、`BookTracker` 计数与 `RESYNCING`（`test_l2_tracker.py:44-67`）、故障注入缺口恢复与重复丢弃（`test_l2_mock.py:62-84`）。代码在 `level2/tracker.py:72-73` 已统计 `stale_epoch_dropped`，但单测未在 `BookTracker` 层断言该计数器（见建议项 #2）。 |
| 4 | 录制后回放得到完全一致的盘口 | 通过 | `conda run -n stock python -m pytest -q tests/level2/test_l2_replay.py -k test_replay_reproduces_books`<br>输出：`1 passed, 5 deselected in 0.06s`<br>`conda run -n stock python -m pytest -q tests/level2/test_l2_end_to_end.py`<br>输出：`1 passed in 0.16s` | 已读 `test_l2_replay.py:57-64` 与 `test_l2_end_to_end.py:21-53`：含注入缺口/重复与重同步快照的录制经 `ReplayProvider` 回放后，各股票 `state_key()` 与实时重建一致，且文件头 `simulated=True`、`run_mode=mock`。 |
| 5 | 现有测试全部通过；`level2:` 配置段不影响既有 `settings` | 通过 | `conda run -n stock python -m pytest -q tests`<br>输出：`318 passed in 2.07s`<br>`conda run -n stock python -m pytest -q tests --ignore=tests/level2`<br>输出：`227 passed in 0.61s`<br>`conda run -n stock python -m pytest -q tests/level2/test_l2_config.py`<br>输出：`16 passed in 0.03s` | 已读 `test_l2_config.py:73-76`（`test_existing_settings_ignore_level2_section`）并核查 `git diff --stat main...HEAD`：未改动任何既有 `.py` 文件与 `requirements.txt`。 |
| R1 | 100/102/103 重同步、`per_symbol` 与 `per_channel` 序号域、全缓存连续性检查 | 通过 | `conda run -n stock python -m pytest -q tests/level2/test_l2_sequencer.py`<br>输出：`15 passed in 0.02s` | 已读 `test_l2_sequencer.py:39-169`：覆盖 100/102/103 重同步及 `BookTracker` 真值对齐、缓存中间断档（103/105）触发 `resubscribe_symbols`、`per_symbol` 同通道独立编号、`per_channel` 缺口暂停全域并在全部快照到齐后恢复、epoch 切换、缓存条数/时长溢出与 `NONE` 降级。 |
| R2 | 精确价格刻度、拒绝不对齐价格、保留 sub-penny 档位不合并 | 通过 | `conda run -n stock python -m pytest -q tests/level2/test_l2_models.py tests/level2/test_l2_book.py`<br>输出：`18 passed in 0.01s` | 已读 `test_l2_models.py:18-26`（`Decimal("0.0001")` 往返、`101.005` 抛 `PriceAlignmentError`）与 `test_l2_book.py:47-63`（不对齐返回 `MISALIGNED_PRICE` 且盘口不变；`0.5001` 与 `0.5002` 保持为 2 档）。回放时未消费文件头 `price_tick` 见建议项 #3。 |
| R3（M1 范围） | 虚拟时钟、回放倍速不改变盘口与质量、消费端独立判定过期 | 通过 | `conda run -n stock python -m pytest -q tests/level2/test_l2_tracker.py tests/level2/test_l2_replay.py`<br>输出：`14 passed in 0.08s` | 已读 `test_l2_tracker.py:29-41`（仅凭 `last_valid_book_ns` 与调用方 `now_ns` 判 `STALE`，仅成交到达不刷新）与 `test_l2_replay.py:67-105`（`1.0` / `10.0` / `None` 三种倍速下盘口与 `quality(s, clock.now_ns())` 完全一致；停流推进虚拟时钟 10s 后变 `STALE`；虚拟时钟不倒退）。CLI 回放日志问题见建议项 #1。 |
| R8 | 录制路径被 git 忽略、录制默认关闭 | 通过 | `conda run -n stock python -m pytest -q tests/level2/test_l2_config.py tests/level2/test_l2_recorder.py`<br>输出：`test_l2_config.py`: `16 passed`；`test_l2_recorder.py`: `10 passed`<br>`git check-ignore -v state/level2/recordings/x/X.jsonl.gz`<br>输出：`.gitignore:26:state/	state/level2/recordings/x/X.jsonl.gz` | 已读 `test_l2_config.py:24-29, 36-50`（默认 `RecordConfig(enabled=False, path="state/level2/recordings")`）与 `test_l2_recorder.py:151-154`（`git check-ignore` 返回码 0）。 |
| R9 | 文件头、分区快照开头、重同步快照、`.partial` 原子发布、截断报错、跨天分区 | 通过 | `conda run -n stock python -m pytest -q tests/level2/test_l2_recorder.py`<br>输出：`10 passed in 0.05s` | 已读 `test_l2_recorder.py:42-149`：覆盖文件头与往返、关闭前仅存在 `.partial` 且拒绝读取、截断 gzip 报 `RecordingError`（含文件名）、坏 JSON 报行号、未知 `format_version` 拒绝、`recover_partial` 救回完整行、美东午夜跨天两文件均以快照开头且记录 `skipped_before_snapshot`、`kind: resync_snapshot` 与拒绝覆盖已有文件。 |
| R10 | `capabilities()`、按股票返回订阅结果、记录实际授予档数 `depth_granted` | 通过 | `conda run -n stock python -m pytest -q tests/level2/test_l2_mock.py tests/level2/test_l2_service.py -k "granted_depth or rejected_symbols or reconnect_over_local_socket"`<br>输出：`5 passed, 12 deselected in 0.47s` | 已读 `test_l2_mock.py:105-129`（`max_depth=5` 请求 10 返 `depth_granted=5`、`max_symbols=1` 拒第 2 只并给 `reason="symbol limit"`、盘口实际档数不超过授予档数）、`test_l2_service.py:75-79`（跳过被拒股票并记录 `stats.granted_depth == {"AAA": 5}`）与 `test_l2_replay.py:108-119`。 |
| R11（M1 范围） | 真实本地 socket 上的断线重连与心跳超时重连 | 通过 | `conda run -n stock python -m pytest -q tests/level2/test_l2_service.py`<br>输出：`8 passed`（含 `test_reconnect_over_local_socket_after_close`、`test_reconnect_over_local_socket_after_heartbeat_timeout`、`test_backoff_delays_double_and_cap`） | 已读 `test_l2_service.py:42-182`：在 `127.0.0.1:0` 起真实 `asyncio` TCP 服务器，分别测试中途主动断开与停止发包（200ms 心跳超时）；验证 `reconnects >= 1`、`heartbeat_timeouts == 1`、`connection_epoch` 递增及最终盘口与服务端真值一致。 |

---

## 二、手工端到端验证（仅使用仓库外 `/tmp/l2_qa_verify` 临时数据）

| 检查项 | 结论 | 执行命令 | 关键输出 |
|---|---|---|---|
| CLI `mock` 模式录制 2 秒 | 通过 | `conda run -n stock python -m level2.service --config /tmp/l2_qa_verify/mock.yaml --seconds 2` | 退出码 `0`；日志：`final quality duplicates=0 gaps=0 status=ok symbol=MSFT`、`status=ok symbol=TSLA`、`stopped events=1323 reconnects=0 resyncs=0`。 |
| 检查录制文件及文件头 `simulated: true` | 通过 | `find /tmp/l2_qa_verify/rec -type f -ls && for f in /tmp/l2_qa_verify/rec/*/*.jsonl.gz; do echo "=== $f ==="; gzcat "$f" \| head -n 2; done` | 生成 `2026-12-23/MSFT.jsonl.gz`（661 行 = 1 文件头 + 660 事件）与 `TSLA.jsonl.gz`（664 行 = 1 文件头 + 663 事件）；文件头均为 `{"kind":"header","format_version":1,"provider":"mock",...,"price_tick":"0.0001","run_mode":"mock","simulated":true}`；第 2 行均为 `"kind":"snapshot"`。 |
| CLI `replay` 模式回放单个录制文件 | 通过（附建议项 #1） | `conda run -n stock python -m level2.service --config /tmp/l2_qa_verify/replay.yaml --replay /tmp/l2_qa_verify/rec/2026-12-23/MSFT.jsonl.gz`（以及附加 `--speed 100`） | 退出码 `0`；日志：`final quality duplicates=0 gaps=0 status=stale symbol=MSFT`、`stopped events=660 reconnects=0 resyncs=0`。回放事件数与录制完全一致且无缺口/重复，但结束日志因使用墙钟将状态打印为 `stale`（详见建议项 #1）。 |
| CLI 在 `level2` 关闭时拒绝运行（退出码 2） | 通过 | `conda run -n stock python -m level2.service --config /tmp/l2_qa_verify/disabled.yaml; echo "EXIT_CODE=$?"`（并额外验证无 `level2:` 段的 `base_only.yaml`） | stderr：`/tmp/l2_qa_verify/disabled.yaml: level2.enabled is false; nothing to do`，`EXIT_CODE=2`；无 `level2:` 段同样输出 `level2.enabled is false; nothing to do` 且 `EXIT_CODE=2`。 |
| `git check-ignore` 校验录制路径 | 通过 | `git check-ignore -v state/level2/recordings/x/X.jsonl.gz` | 退出码 `0`；输出：`.gitignore:26:state/	state/level2/recordings/x/X.jsonl.gz`。 |
| `settings.load_settings` 兼容性（有无 `level2:` 段结果一致） | 通过 | `conda run -n stock python -c 'import settings; a = settings.load_settings("/tmp/l2_qa_verify/base_only.yaml"); b = settings.load_settings("/tmp/l2_qa_verify/base_with_l2.yaml"); print("equal:", a == b); print("a:", a)'` | 输出：`equal: True`，两者均返回 `Settings(timezone='America/Toronto', daily_brief='16:10', intraday_minutes=10, notify_method='console', report_language='zh', defaults=TickerDefaults(alert_threshold=5.0, intraday=True, research=True))`。 |

临时目录 `/tmp/l2_qa_verify` 已在验证完成后清理。

---

## 三、发现的问题与建议

未发现阻塞问题。以下 3 项为非阻塞建议：

### 1. [建议] CLI 回放模式结束时使用墙钟计算 `final quality`，导致回放历史文件必然日志打印 `status=stale`

- **位置**：`level2/service.py:203-204`、`level2/service.py:251-254`
- **触发方式**：先用 `mock` 录制一段文件，等待超过 `stale_after_ms`（默认 3 秒）后执行：
  `conda run -n stock python -m level2.service --config /tmp/l2_qa_verify/replay.yaml --replay /tmp/l2_qa_verify/rec/2026-12-23/MSFT.jsonl.gz`
- **预期结果**：回放模式下 `_build()` 已创建 `VirtualClock`，结束汇总 `tracker.quality(symbol, now)` 应使用该虚拟时钟的 `clock.now_ns()`，正常回放结束打印 `status=ok`。
- **实际结果**：`_build()` 未将 `clock` 返回给 `main()`，`main()` 第 251 行固定取 `now = time.time_ns()`（系统墙钟），导致任何超过 3 秒前的录制文件在 CLI 回放结束时都打印 `final quality duplicates=0 gaps=0 status=stale symbol=MSFT`。

### 2. [建议] `BookTracker` 层缺少对 `DataQuality.stale_epoch_dropped` 计数器的单元测试

- **位置**：`level2/tracker.py:72-73`、`tests/level2/test_l2_tracker.py:59-67`
- **触发方式**：检查验收项 3（“过期 epoch 被检出并计数”）的测试覆盖。
- **预期结果**：在 `tests/level2/test_l2_tracker.py` 中覆盖向 `BookTracker` 投喂低 `connection_epoch` 事件并断言 `quality(...).stale_epoch_dropped == 1`。
- **实际结果**：当前仅在 `tests/level2/test_l2_sequencer.py:124-128` 断言 `Sequencer` 返回 `dropped == "stale_epoch"`，`BookTracker.quality().stale_epoch_dropped` 尚未被单元测试直接断言。

### 3. [建议] 回放路径未按架构 R2 从录制文件头读取 `price_tick` 应用到 `OrderBook`

- **位置**：`level2/providers/replay.py:53-54`、`level2/service.py:232`、`level2/tracker.py:49`
- **触发方式**：用 `price_tick: 0.0001` 录制包含 sub-penny 价位的文件，再用 `price_tick: 0.01` 的配置回放该文件。
- **预期结果**：按 `docs/level2/m0/04-architecture.md` 第 9 节 R2（“写在录制文件头里，回放时从文件头读取”），回放应以录制文件头里的 `price_tick` 作为该股票的刻度（或在不一致时显式报错）。
- **实际结果**：`ReplayProvider.connect()` 将文件头保存到 `self.headers` 后未向下传递，`BookTracker` 始终使用 `config.price_tick` 初始化 `PriceScale`。


---

## 第 2 轮复查

- 复查范围：仅复查第 1 轮提出的 3 条建议、全量测试套件与仓库外临时目录 CLI 录制/回放验证。
- 复查提交：`24c199e`（及回应文档 `3471525` `docs/team/level2-m1/response.md`）
- 复查结论：**3 条建议均已修复并通过，全量测试与手工 CLI 录制/回放均通过，无新增问题。**

### 一、第 1 轮 3 条建议逐条复查

| 建议 | 结论 | 验证依据（代码、命令与关键输出） |
|---|---|---|
| 1. CLI 回放结束日志使用墙钟导致误报 `status=stale` | 通过 | 已核查 `level2/service.py:249-269, 326-331`：`_build()` 返回包含回放 `clock.now_ns` 的 `_Run`，`main()` 以 `run.now_ns()` 计算 `final quality` 并附带 `run_mode` 与 `simulated` 字段。<br>命令：`conda run -n stock python -m pytest -v tests/level2/test_l2_review_fixes.py -k "test_f3 or test_f4 or test_f5"`<br>输出：`test_f4_replay_at_real_speed_is_complete PASSED`、`test_f4_cli_replay_reports_quality_in_replay_time PASSED`（断言回放历史时间录制文件输出 `status == "ok"`、`run_mode == "replay"`、`simulated is True`）。手工 CLI 复测亦输出 `status=ok`（见下表）。 |
| 2. `BookTracker` 层缺少对 `stale_epoch_dropped` 的单元测试断言 | 通过 | 已核查 `tests/level2/test_l2_review_fixes.py:103-122`：`test_f3_old_epoch_dropped_even_without_sequence` 与 `test_f3_old_epoch_dropped_before_new_epoch_arrives` 均在 `BookTracker.begin_epoch(1)` 后投喂旧 epoch 事件并直接断言 `t.quality("AAA", 0).stale_epoch_dropped == 1`。<br>命令：同上 `-k "test_f3 or test_f4 or test_f5"`<br>输出：`test_f3_old_epoch_dropped_even_without_sequence PASSED`、`test_f3_old_epoch_dropped_before_new_epoch_arrives PASSED`、`test_f3_service_announces_new_epoch_to_tracker PASSED`。 |
| 3. 回放路径未按 R2 使用录制文件头里的 `price_tick` | 通过 | 已核查 `level2/providers/replay.py:67-69`（`ReplayProvider.price_scale()` 读取 `header.price_tick`）、`level2/service.py:199-201`（订阅后调用 `tracker.set_scale()`）与 `level2/tracker.py:59-63`（按股票保存 `PriceScale`）；`tests/level2/test_l2_review_fixes.py:164-168` 用 `0.0001` 录制 `0.5001` 价位并在 `price_tick=0.01` 配置下回放成功。<br>命令：同上 `-k "test_f3 or test_f4 or test_f5"`<br>输出：`test_f5_replay_uses_recorded_price_tick PASSED`（总计 `6 passed, 25 deselected in 0.26s`）。 |

### 二、全量回归与手工 CLI 录制/回放复测

| 检查项 | 结论 | 执行命令 | 关键输出 |
|---|---|---|---|
| 全量测试套件 | 通过 | `conda run -n stock python -m pytest -q tests` | `349 passed in 2.40s`（较第 1 轮新增 31 项回归测试，0 失败） |
| CLI `mock` 录制 2 秒（仓库外 `/tmp/l2_qa_verify_r2`） | 通过 | `conda run -n stock python -m level2.service --config /tmp/l2_qa_verify_r2/mock.yaml --seconds 2` | 退出码 `0`；日志：`final quality duplicates=0 gaps=0 run_mode=mock simulated=True status=ok symbol=MSFT`、`status=ok symbol=TSLA`、`stopped events=1300 reconnects=0 resyncs=0 run_mode=mock simulated=True`；生成 `2026-12-23/MSFT.jsonl.gz`（649 行，文件头 `"simulated":true`）与 `TSLA.jsonl.gz`（653 行，文件头 `"simulated":true`）。 |
| CLI `replay` 回放录制文件（间隔约 21 秒后、`stale_after_ms: 500`） | 通过 | `conda run -n stock python -m level2.service --config /tmp/l2_qa_verify_r2/replay.yaml --replay /tmp/l2_qa_verify_r2/rec/2026-12-23/MSFT.jsonl.gz` | 退出码 `0`；日志：`final quality duplicates=0 gaps=0 run_mode=replay simulated=True status=ok symbol=MSFT`、`stopped events=648 reconnects=0 resyncs=0 run_mode=replay simulated=True`（不再误报 `status=stale`，回放事件数 648 与文件行数 649 - 1 完全一致）。 |

临时目录 `/tmp/l2_qa_verify_r2` 已在复测完成后清理。
