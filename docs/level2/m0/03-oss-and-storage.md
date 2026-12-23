# 开源复用与存储评估（M0）

## 结论摘要

- 假设：M1-M4 的主存储先采用分区 Parquet 文件：录入追加成本低、回放稳定、无需常驻数据库进程，并可由只读 DuckDB 做按需查询；先不引入服务器数据库或完整交易引擎。
- 假设：M1-M4 同时保留一个轻量接口和序列号校验，录制格式按 `ticker/date/level/update_type` 分区；是否保留特定档位原始字段由实际数据源精度决定。
- 假设：M7 前不依赖任何第三方微观结构特征包；先用本项目小型确定性实现 OBI、microprice 和 OFI，并用单元测试固定公式。
- 假设：只有在需要毫秒级实时查询、并发写入或高频回测时才重访存储方案；估算每天超过约 10 GB 未压缩数据、或连续写入并发和在线点查成为瓶颈时，应考虑 SQLite+Parquet 或 PostgreSQL/TimescaleDB。

## Part A：开源构建块

查证日期：2026-12-23。已核实项均来自公开 GitHub 或 PyPI 元数据；贡献者数是 GitHub API 返回的贡献者条目数，不等于仍活跃的维护者数。未查到项不得推断。

### A1. 盘口重建与 L2 数据结构

| 候选项 | 已核实的维护与许可信息 | Python 支持 | 推荐 | 一行理由 |
|---|---|---|---:|---|
| sortedcontainers | 已核实：GitHub 最后提交 2024-03-08；GitHub API 约 24 名贡献者条目、72 个开放 issue；PyPI 最新版 2.4.1 发布于 2021-05-16，许可证为 Apache-2.0。源码：https://github.com/grantjenks/python-sortedcontainers | PyPI 未声明 `requires_python`，未查到明确下限；不能据此推断兼容性。 | 借用 ideas | 可复用的排序容器成熟且轻量，但维护已停滞于公开提交，适合借用实现思路或按需引入，不应承担完整盘口业务语义。 |
| Databento Python SDK (`databento`) | 已核实：最后提交 2026-12-22；约 22 名贡献者条目、0 个开放 issue；PyPI 最新上传 2026-12-22；Apache-2.0；源码与包：https://github.com/databento/databento-python https://pypi.org/project/databento/ | PyPI `requires_python >=3.11`。 | 依赖（若选 Databento） | 若数据源确实采用 Databento，其 MBP/MBO 解码和类型模型可直接复用；成本、历史覆盖和接入可用性仍由数据源调研决定。 |
| `ib_async` | 已核实：最后提交 2026-12-15；约 42 名贡献者条目、4 个开放 issue；PyPI 最新上传 2026-12-07；BSD-2-Clause；源码：https://github.com/ib-api-reloaded/ib_async | PyPI `requires_python >=3.11`。 | 依赖（若选 IBKR） | 活跃的 `ib_insync` 兼容替代，适合 IBKR 市场深度接入，但仍需自行处理快照、增量、序列和数据级别语义。 |
| `ib_insync` | 已核实：仓库已归档，最后提交 2024-03-14；约 36 名贡献者条目、19 个开放 issue；BSD-2-Clause；源码：https://github.com/erdewit/ib_insync https://pypi.org/project/ib-insync/ | PyPI `requires_python >=3.6`。 | 跳过（新项目） | 老版已归档，新接入应选 `ib_async` 或完全按项目抽象实现；旧实现可用于核对 IBKR 行为。 |
| NautilusTrader | 已核实：最后提交 2026-12-23；约 254 名贡献者条目、139 个开放 issue；LGPL-3.0；Python 支持 `<3.15,>=3.12`；源码：https://github.com/nautechsystems/nautilus_trader https://pypi.org/project/nautilus-trader/ | PyPI 最新上传 2026-08-02；要求 Python `>=3.12,<3.15`。 | 借用 ideas | Order Book 和回放能力完整，但完整交易平台体量和 LGPL 约束不符合本项目最小依赖目标；可借用快照/增量模型或作为后续强回放选项评估。 |
| `hftbacktest` | 已核实：最后提交 2025-12-23；约 25 名贡献者条目、27 个开放 issue；MIT；源码：https://github.com/nkaz001/hftbacktest https://pypi.org/project/hftbacktest/ | PyPI `requires_python >=3.11`；最新上传 2025-12-10。 | 借用 ideas | 工具偏高频交易、队列位置、延迟和撮合回测，买入实盘完整引擎对小型只读监控项目过重；可借用回放与延迟思路。 |
| `pylob` | 已核实：最后提交 2023-01-14；约 1 名贡献者条目、4 个开放 issue；GitHub 未识别许可证；源码：https://github.com/deltaleap/pylob | 未查到明确 PyPI 或 `requires_python` 声明。 | 跳过 | 维护规模小且许可证不明，无法作为生产依赖。 |
| `LimitOrderBook-Python` | 已核实：最后提交 2021-04-11；约 1 名贡献者条目、0 个开放 issue；无许可证识别；源码：https://github.com/RuchiShrivastava553/LimitOrderBook-Python | 未查到 PyPI 或 Python 支持声明。 | 跳过 | 教学型仓库、长期未更新且许可证不明。 |

### A2. 微观结构特征库（OBI、OFI、microprice）

| 借鉴对象 | 已核实或未查到 | 推荐 | 一行理由 |
|---|---|---:|---|
| 项目内公式实现 | 假设：best bid/ask、加权中间价、10 档加权 OBI、交易驱动 OFI 都可在项目内用小型纯函数实现，不依赖第三方包。 | 借用 ideas / 依赖本项目实现 | 最小依赖，公式可按单位测试固定；应区分由显示档位变化推断的取消与已确认成交。 |
| `revantmendiratta/ofi-feature-construction` | 已核实：单贡献者、单份脚本、最后提交 2025-06-14、0 个开放 issue、GitHub 未识别许可证；源码：https://github.com/revantmendiratta/ofi-feature-construction | 借用 ideas | 可参考特征定义或输入字段，但不是已验证的可安装、可维护库；许可证和测试状态不足以依赖。 |
| 现有维护中的独立 Python OBI/OFI/microprice 包 | 未解决问题：公开搜索未找到具备稳定发布、清晰许可证、活跃维护和 Python 包支持的成熟通用库。未查到不代表不存在，只代表本次公开检索未找到。 | 跳过依赖 | 不引入包装薄弱或维护不明的包；公式与经济假设应在文档中由项目自管。 |

### A3. 回放与回测

| 候选项 | 已核实信息 | 推荐 | 一行理由 |
|---|---|---:|---|
| Parquet 文件 + 项目自建轻量回放 | 假设：M1-M4 的 10 档更新、成交、序列号和 source metadata 足以由迭代器按时间排序重放；不存在第三方回测引擎依赖。 | 依赖（项目内回放） | 最符合只读、小型、可独立测试的要求；先验证数据质量、特征和信号，再决定是否引入撮合引擎。 |
| `hftbacktest` | 已核实：上述维护与许可信息；公开项目定位为高频交易、市场做市、队列和延迟回测。源码：https://github.com/nkaz001/hftbacktest | 借用 ideas | 对本项目的撮合订单和执行成本能力很强，但体量、假设和 crypto 样例与美股只读监控不匹配。 |
| NautilusTrader | 已核实：上述维护与许可信息；LGPL-3.0、强大的交易与回放架构。源码：https://github.com/nautechsystems/nautilus_trader | 借用 ideas（M4 后评估） | 若未来需要策略生命周期、事件撮合或多资产引擎再评估；M1-M4 引入会显著增加编译、运行与许可管理成本。 |

### A4. ML 时间序列评估

| 候选项 | 已核实信息 | 推荐 | 一行理由 |
|---|---|---:|---|
| `scikit-learn` `TimeSeriesSplit` | 已核实：最后提交 2026-12-23；约 3607 名贡献者条目、2222 个开放 issue；BSD-3-Clause；PyPI 要求 Python >=3.12；源码：https://github.com/scikit-learn/scikit-learn https://pypi.org/project/scikit-learn/ | 依赖（基础 CV） | 适合标准按时间分割、walk-forward 骨架；它不是自动 purged/embargo 解决方案。 |
| skfolio `CombinatorialPurgedCV` | 已核实：最后提交 2026-12-23；约 66 名贡献者条目、50 个开放 issue；BSD-3-Clause；PyPI 要求 Python >=3.10；文档明确提供 purged 与 embargo 参数：https://skfolio.org/generated/skfolio.model_selection.CombinatorialPurgedCV.html https://github.com/skfolio/skfolio | 借用 ideas（M7 评估） | 支持金融序列泄漏控制，但主要面向投资组合与因子模型；M4-M7 评估时可复用其拆分理念或实现，不必为微观结构项目引入整个组合优化依赖。 |
| `timeseriescv`（sam31415） | 已核实：最后提交 2022-02-15；约 5 名贡献者条目、4 个开放 issue；MIT；源码：https://github.com/sam31415/timeseriescv https://pypi.org/project/timeseriescv/ | 跳过 | PyPI 最后发布为 2018-09-07，公开维护停滞，功能不明显优于现有项目自建或 sklearn。 |
| mlfinlab | 已核实：最后提交 2023-10-02；约 3 名贡献者条目、49 个开放 issue；GitHub 未识别可验证的 SPDX 许可证；源码：https://github.com/hudson-and-thames/mlfinlab；PyPI 包未查到公开可用版本。 | 跳过依赖 | 可借用交叉验证的学术公式思路，但许可证状态、维护状态和可复现包不存在，不能直接依赖。 |

## Part B：存储选型

### B1. 工作负载估算

- 假设：常规交易时长按 390 分钟（6.5 小时）即 23,400 秒计算。
- 假设：监控范围为 5-20 个美股 ticker。
- 假设：每个 ticker 每秒产生 10-100 条 10 档 MBP 更新事件。
- 假设：每个 ticker 每秒产生 0.5-5 条成交事件。
- 假设：归一化的 MBP 记录按 128-512 字节、成交记录按 64-128 字节估算；不假设压缩率或供应商原始格式。
- 假设：低端日事件量约 `5×10×23,400 + 5×0.5×23,400 = 1.2285×10^6`，约 123 万条。
- 假设：高端日事件量约 `20×100×23,400 + 20×5×23,400 = 49.14×10^6`，约 4914 万条。
- 假设：按本地归一化字节模型，低端约 `1.17m×128 + 58.5k×64 ≈ 153 MB/天`，高端约 `46.8m×512 + 2.34m×128 ≈ 24 GB/天`。
- 假设：未压缩数据的月存储量约 4.6 GB-720 GB，年存储量约 56 GB-8.8 TB；实际压缩率取决于字段、档位变化及供应商。
- 未解决问题：真实供应商的 MBP 是增量或完整快照、每秒更新量、每条消息档位数和网络报文字段，必须在选定数据源后重新测量。

### B2. 存储方案比较

| 方案 | append-heavy 录制 | 回放速度 | Ad-hoc 分析 | 运维负担 | 新依赖与体量 | 成本 |
|---|---|---|---|---|---|---|
| 分区 Parquet 文件 | 假设：适合批量追加，以分钟/小时文件为批次追加；不适合每条事件立刻打开文件追加。 | 假设：按 ticker、日期、序列号裁剪后可快速顺序回放，列裁剪对特定字段友好。 | 假设：配合 DuckDB/Polars 可高效做筛选、聚合和全历史查询。 | 假设：最低；无数据库服务器，需处理文件关闭、原子性和小文件合并。 | 假设：需要一套列存格式依赖（例如 PyArrow）；具体 wheel/容器体积未查到，不在此报数字。 | 假设：本地磁盘为主，云对象存储按数据量计费；相同空间下通常低于数据库托管费。 |
| DuckDB | 假设：直接表插入可覆盖当前估算量级，但持续逐行插入不如批量导入；最适合批量落盘或每批刷新。 | 假设：列存和向量化执行适合回放、聚合和特征重算；可直接查询 Parquet。 | 假设：本项目中分析能力最强的嵌入式选项之一，支持 SQL。 | 假设：嵌入式、无外部服务器；需管理本地文件锁和并发写入。 | 假设：单包嵌入式数据库，体量和现有环境兼容性未查到。 | 假设：本地无服务费；使用云存储时另计存储和传输。 |
| SQLite | 假设：事务和单文件追加简单可靠；中高端估算下批量插入和后续索引仍可用，但应避免逐条提交。 | 假设：按 ticker、时间和主键索引可回放；原始大批量分析比列存慢。 | 假设：SQL 能力足够但长时聚合会弱于列存或关系型分析型配置。 | 假设：嵌入式、运维最低；需要设计 WAL、主键和索数据。 | 假设：Python 标准库可用，无新增数据库进程；无需额外数据库包。 | 假设：只需本地磁盘。 |
| PostgreSQL | 假设：批量 COPY 或时间分区表适合持续追加和并发多消费者。 | 假设：索引和分区可做时间范围回放，但大规模顺序扫描通常需更强硬件。 | 假设：SQL 和生态最完整，适合 ad-hoc、并发查询和应用集成。 | 假设：需要服务器、备份、监控和扩容；对 M1-M4 小项目属于过度基础设施。 | 假设：新服务器进程和客户端依赖；精确体量未查到。 | 假设：本地约 5-20 美元/月小型 VPS；托管数据库会更贵。 |
| TimescaleDB | 假设：为时间序列追加和分区优化；超量历史可压缩但需管理分块和策略。 | 假设：适合时间范围回放和按 ticker 查询；列或对象存储回放对全量特征重算未必更便宜。 | 假设：PostgreSQL SQL 能力完整，时序函数和连续聚合提供额外优势。 | 假设：PostgreSQL 运维基础上再管理压缩、分块、保留策略和升级。 | 假设：需要 PostgreSQL 扩展或托管产品；精确安装和二进制体量未查到。 | 假设：托管或 VPS 成本通常高于嵌入式方案。 |

### B3. M1-M4 推荐与重访条件

- 假设：推荐分区 Parquet 文件作为唯一主存储；录制过程按批次追加，DuckDB 只作为只读分析和回放入口，不作为主并发写入库。
- 假设：采用 `ticker + date + hour` 分区、原子文件名、批次内固定字段和每条记录携带 source/sequence/received_at 的方案，先由 M1 回放测试验证数据完整性。
- 假设：回访 DuckDB 直接表存储的条件是需要跨进程共享、并发读取或频繁增量更新。
- 假设：回访 SQLite 的条件是需要小型本地单进程状态、快速按 key 查询或较低复杂度的数据版本管理。
- 假设：回访 PostgreSQL/TimescaleDB 的条件是持续写入超过约 10 GB/天、多进程实时点查、超过单机磁盘、或需要多用户共享且已有运维能力。
- 未解决问题：达到何种压缩率、供应商原始包大小和真实更新频率，将影响这里的阈值。

官方能力参考（已核实，查证日期 2026-12-23）：

- Apache Parquet 格式：https://parquet.apache.org/docs/
- DuckDB 官方文档：https://duckdb.org/docs/
- SQLite WAL：https://sqlite.org/wal.html
- PostgreSQL 官方文档：https://www.postgresql.org/docs/
- TimescaleDB 官方文档：https://docs.timescale.com/

## Part C：基础设施成本估算（本地机器与小型 VPS）

本节全部为估算，不构成报价。

- 假设：本地机器已具备，可复用现有 Python 环境；采集进程只增加一台常开设备的增量电力，不购买新硬件。
- 假设：增量功耗按 30-100 W、美国电价按 $0.15/kWh 计算。月增量电费约 `30×730/1000×0.15=$3.29` 至 `100×730/1000×0.15=$10.95`；未计折旧、网络和维护成本。
- 假设：若已购买一台闲置机器且平均功耗由原用途共享，新增直接成本可接近 $0/月，但会增加更换硬件和磁盘故障风险。
- 假设：小型 VPS 按 1-2 vCPU、2-4 GB RAM、20-100 GB SSD 或等效存储估算，常规月费约 $5-20/月；不包含托管数据库、流量溢价和数据源费用。
- 假设：本地磁盘按 1-2 TB消费级固态或网络存储估算，现价和寿命未查到；若只为 M1-M4 原型，建议保留至少 2 倍 30 天估算数据量的余量。
- 假设：采用本地机器更适合 M1-M4 原型：零或低固定基础设施费、便于调试，但有断电、网络、磁盘和房间停电风险。
- 假设：采用小型 VPS 更适合必须持续在线的采集；它增加月费和运维，但不依赖本地机器上电，若回传到本地或对象存储还需考虑外网流量。
- 未解决问题：生产供应商是否要求专线、云地理位置、实时流量成本、许可和数据展示限制，未能在不选数据源时定价。
