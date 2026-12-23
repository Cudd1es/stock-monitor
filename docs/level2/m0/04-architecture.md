# M0-04 架构提案、接口、路线图、风险与验收标准

作者：Claude（lead）。状态：草稿，等 01/02/03 报告回来后修订；需 Codex 审查。

本文档对应原计划第 13 节的 3、4、6、8、9 项。依赖具体数据源或存储的地方标为“待定”，等 02、03 报告。

## 1. 设计原则（来自原计划，这里落成具体约束）

- **两个进程，用文件交接。** 现有系统是同步、定时轮询的（`monitor.run_loop` 每 N 分钟跑一次 LangGraph）。实时盘口需要常驻、异步的进程。两者不合并：
  - `level2` 采集进程（新增，asyncio）：数据源 → 重建盘口 → 计算特征 → 检测信号 → 写入记录文件和“摘要”。
  - 现有 LangGraph 进程：新增一个 `microstructure` 节点，**只读取最新摘要**，不连数据源、不算特征。
- LLM 只看聚合后的摘要和信号（每只股票每次检查几百个 token），不看原始事件。
- 计算、信号、去重全是确定性 Python，能单独测试。
- 只读，没有任何下单代码路径。
- **模拟数据从结构上就标记出来**：所有事件都带 `source` 字段，模拟数据源写 `"mock"`；摘要和 Discord 消息只要用了模拟数据，就必须打上 `[SIMULATED]`。

## 2. 架构

```text
+--------------------- level2 process (asyncio, new) ----------------------+
|                                                                          |
|  MarketDataProvider (mock | replay | <vendor>)                           |
|        | async iterator of MarketEvent                                   |
|        v                                                                 |
|  Validator / Sequencer -- gap / duplicate / stale -> DataQuality         |
|        |                         \                                       |
|        v                          +--> Recorder (append, see storage)    |
|  OrderBook (per ticker) -- reconstruct from snapshot + deltas            |
|        |                                                                 |
|        v                                                                 |
|  FeatureEngine -- point features + rolling windows (1s..5m)              |
|        |                                                                 |
|        v                                                                 |
|  SignalDetector -- rules, thresholds from config, cooldown / dedup       |
|        |                                                                 |
|        v                                                                 |
|  SummaryWriter -> state/level2/summary/<TICKER>.json (atomic replace)    |
|                -> state/level2/signals.jsonl (append)                    |
+--------------------------------------------------------------------------+
                 | files (decoupled; LangGraph never blocks on the stream)
                 v
+------------- existing LangGraph process (sync, unchanged) ---------------+
| supervisor -> price -> [microstructure] -> judge -> news -> research     |
|            -> brief -> notify                                            |
| microstructure node: read summaries, drop stale ones, attach to context  |
+--------------------------------------------------------------------------+
```

根据 01 审计报告做的修订：
- **节点位置放在 `price` 之后、`judge` 之前，而不是 `judge` 之后。** 现有盘中流程在没有价格告警时直接结束（`main_workflow.py:144-147`），报告股票也只从价格告警里取（`main_workflow.py:52-60`）。只有盘口信号、没有价格告警的情况，必须把提前退出条件改成“价格告警和盘口信号都为空”，报告股票取两者的并集。`alert_rows` 仍只放价格行，信号单独放在 `signal_rows`。
- **只有 LangGraph 进程发通知、写去重记录。** 现有 `AlertStore` 没有跨进程锁，两个进程同时写会互相覆盖（`monitor.py:125-171`）。所以采集进程只写摘要和信号文件，不发 Discord、不碰 `state/alerts.json`。信号的冷却用新的独立记录（按 来源/股票/类型/方向 分组，只有送达成功才推进），不改旧的 JSON 格式。
- 即时触发不新增第三种 `kind`（`core.py:86-100` 会因为找不到报告类型而失败），而是复用 intraday 调用，限定到被触发的股票。

触发方式分两步：
- **M5a（先做）**：现有的定时检查读取摘要。改动最小，不改调度。
- **M5b（可选）**：高强度信号触发一次即时的 intraday 检查（采集进程写一个触发文件，或调用同一个入口函数）。这需要处理与定时检查的并发问题，单独批准。

为什么用文件而不是消息队列或数据库：这是单机、个人使用的项目，跨进程只需要“最新摘要”这一个读路径。文件是零依赖，也最好测。数据量或读者变多以后再换。

## 3. 目录与模块（沿用现有的平铺风格，新功能放进一个子包）

现有代码是根目录下的平铺模块。新子系统代码量大，放进 `level2/` 包，避免根目录膨胀；对现有模块只做小改动。

```text
level2/
  __init__.py
  models.py        # dataclasses below; no third-party deps
  config.py        # parse and validate the `level2:` section of config.yaml
  providers/
    base.py        # MarketDataProvider ABC
    mock.py        # deterministic simulator (seeded)
    replay.py      # replays recorded files at 1x / Nx / max speed
    <vendor>.py    # TBD after provider decision
  book.py          # OrderBook reconstruction, sequencing, quality flags
  features.py      # pure functions + RollingWindow
  signals.py       # detectors, cooldown/dedup store
  summary.py       # build and write MicrostructureSummary
  recorder.py      # storage backend (TBD, see 03 report)
  service.py       # asyncio wiring; entry: python -m level2.service
docs/level2/
  features.md      # math definitions of every feature (M2 deliverable)
tests/level2/...
```

对现有代码的改动（M5 之前不改）：`settings.py` 识别可选的 `level2:` 段，缺省时行为不变；`main_workflow.py` 新增节点；`core.build_context` 接收可选的微观结构段落；`prompts/report.yaml` 增加关于如何解读信号、何时不下方向性结论的规则。具体行号等 01 报告。

## 4. 数据结构（草案）

价格和数量用 `Decimal` 还是 `float`：特征计算用 `float`（numpy 友好，误差对特征无影响），**但价格档位的字典键用整数 tick**，避免浮点数当键时出现重复档位。换算规则见第 9 节 R2（审查后修订）。

```python
# level2/models.py (draft)
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, Tuple

class Side(str, Enum):
    BID = "bid"
    ASK = "ask"

class Granularity(str, Enum):
    MBP = "mbp"        # aggregated size per price level
    MBO = "mbo"        # individual orders with ids
    TOP = "top"        # best bid/ask only (L1)

@dataclass(frozen=True)
class SourceMeta:
    provider: str            # "mock", "replay", "databento", ...
    dataset: str             # vendor dataset / feed name
    venue: Optional[str]     # exchange MIC, None for consolidated
    granularity: Granularity
    simulated: bool          # True for mock; replay inherits from recording

@dataclass(frozen=True)
class EventTime:
    exchange_ns: Optional[int]   # venue timestamp, if provided
    received_ns: int             # local monotonic-aligned wall clock at receipt
    sequence: Optional[int]      # vendor sequence number, if provided

@dataclass(frozen=True)
class PriceLevel:
    price: float
    size: float
    order_count: Optional[int] = None

@dataclass(frozen=True)
class BookSnapshot:
    symbol: str
    time: EventTime
    bids: Tuple[PriceLevel, ...]   # best first
    asks: Tuple[PriceLevel, ...]
    source: SourceMeta

class UpdateAction(str, Enum):
    ADD = "add"; MODIFY = "modify"; DELETE = "delete"   # MBP: size set / level removed
    CANCEL = "cancel"; FILL = "fill"                     # MBO only, when the feed confirms it

@dataclass(frozen=True)
class BookUpdate:
    symbol: str
    time: EventTime
    side: Side
    action: UpdateAction
    price: float
    size: float                    # new level size (MBP) or order size (MBO)
    order_id: Optional[str]        # MBO only
    source: SourceMeta

@dataclass(frozen=True)
class Trade:
    symbol: str
    time: EventTime
    price: float
    size: float
    aggressor: Optional[Side]      # None if the feed does not say; never guessed silently
    source: SourceMeta

class QualityStatus(str, Enum):
    OK = "ok"; DEGRADED = "degraded"; STALE = "stale"; RESYNCING = "resyncing"; UNAVAILABLE = "unavailable"

@dataclass
class DataQuality:
    status: QualityStatus
    last_event_age_ms: Optional[float]
    gaps: int
    duplicates_dropped: int
    crossed_or_locked_books: int
    notes: Tuple[str, ...] = ()
```

“已确认的事件”和“推断的事件”分开：MBP 数据里某档数量变小，可能是成交也可能是撤单。规则是：同一时间窗内有对应成交就记为成交消耗，剩下的部分记为 `inferred_cancel`。只有 MBO 数据源明确给出 `CANCEL` 时才算已确认的撤单。所有特征和信号都带上这个区分。

```python
# level2/providers/base.py (draft)
from abc import ABC, abstractmethod
from typing import AsyncIterator, Sequence, Union

MarketEvent = Union[BookSnapshot, BookUpdate, Trade]

class MarketDataProvider(ABC):
    name: str
    granularity: Granularity

    @abstractmethod
    async def connect(self) -> None: ...
    @abstractmethod
    async def subscribe(self, symbols: Sequence[str], depth: int) -> None: ...
    @abstractmethod
    def events(self) -> AsyncIterator[MarketEvent]: ...
    @abstractmethod
    async def request_snapshot(self, symbol: str) -> BookSnapshot: ...   # used for resync after a gap
    @abstractmethod
    async def close(self) -> None: ...
```

重连、指数退避、心跳超时放在 `service.py` 的通用外层里，不在每个数据源里各写一遍。每个数据源只负责“连上、订阅、产出标准事件”。

```python
# signal and summary (draft)
@dataclass(frozen=True)
class Signal:
    symbol: str
    ts_ns: int
    type: str                    # e.g. "bid_wall", "liquidity_vacuum", "spoofing_like_pattern"
    direction: str               # "bullish" | "bearish" | "neutral"
    strength: float              # 0..1, from rule-specific normalisation
    confidence: float            # 0..1, capped by data quality and granularity
    horizon: str                 # "seconds" | "minutes" | "intraday"
    evidence: dict               # numbers used by the rule, with units
    quality: QualityStatus
    explanation: str             # template-filled, English (translated later by report LLM)
    invalidation: str            # concrete condition, e.g. "bid wall at 101.20 size < 50% of peak"
    simulated: bool

@dataclass(frozen=True)
class MicrostructureSummary:
    symbol: str
    as_of_ns: int
    window: str                  # e.g. "last 5m"
    quality: DataQuality
    features: dict               # small fixed set: spread_bps, obi_5, ofi_1m, depth_10_usd, ...
    signals: Tuple[Signal, ...]  # active, deduped, top-N by strength
    simulated: bool
```

置信度规则：数据质量不是 `OK` 时，置信度上限下调；只有 MBP 数据时，所有“撤单”“疑似幌骗”类信号的置信度上限固定为低值，并且解释里写明“基于聚合档位推断”。

## 5. 配置（草案，缺省即关闭，不影响现有用户）

```yaml
level2:
  enabled: false
  provider: mock            # mock | replay | <vendor>
  depth: 10
  symbols: []               # explicit list only in M1-M4; per-ticker watchlist switch deferred to M5 (see R5)
  stale_after_ms: 3000
  signal_ttl_s: 30          # consumer drops a signal older than this, regardless of summary age (see R3)
  windows: [1s, 5s, 15s, 30s, 1m, 5m]
  record:
    enabled: false              # off by default (see R8)
    path: state/level2/recordings   # under state/, already gitignored (see R8)
  signals:
    cooldown_s: 300
    wall:
      min_size_multiple: 5.0      # level size vs median of top-N levels
      min_persist_s: 10
    vacuum:
      max_depth_ratio: 0.3
    # ... one block per detector, all thresholds live here
```

单股票开关延后到 M5，并且要同步修改 `settings.py` 的解析、校验和读写往返（见 R5）。M1-M4 只用 `level2.symbols` 显式列表。供应商密钥放 `.env`，不放 YAML。

## 6. 存储（待 03 报告）

**已定（老板 2026-12-23）：M1 用标准库写 JSONL.gz，零新依赖。** 按 `state/level2/recordings/<YYYY-MM-DD>/<TICKER>.jsonl.gz` 分区（细节见 R9），每行一个事件，带 `source`、`sequence`、`received_ns`。`recorder.py` 只暴露 `write(event)` / `read(symbol, day)` 接口，以后换格式不影响调用方。M4 需要做大量分析时，再评估换 Parquet + DuckDB（03 报告的推荐），新增 `pyarrow`/`duckdb` 仍需老板批准。

市场范围已定为**只做美股**：交易日历沿用现有的 NYSE 假日逻辑，不需要多场所日历。

## 7. 里程碑路线图与验收标准

每个里程碑单独开分支、单独提交方案、单独验收，前一个通过后才开始下一个。工作量为粗估（假设）。

| 里程碑 | 内容 | 验收标准（全部可自动化验证） | 新依赖 |
|---|---|---|---|
| M1 | `models`、`config`、`providers/base`、`mock`、`book`、`recorder`（JSONL）、`replay` | 1) 模拟数据源固定 seed 时输出可复现；2) 盘口重建：快照+增量后与独立计算的快照逐档一致；3) 人为制造的序号缺口、重复事件、过期事件、交叉盘口都被检出并计数，缺口触发重新同步；4) 录制后回放，重建出的盘口与实时重建完全一致；5) 现有测试全部通过，`level2.enabled: false` 时现有行为不变 | 无 |
| M2 | `features.py` + `docs/level2/features.md` | 1) 每个特征都有公式文档和手算小例子的单元测试；2) 边界情况：空盘口、单边盘口、零数量、交叉盘口时返回 None 而不是抛异常或给出错误值；3) 滚动窗口用事件时间而不是系统时间，回放和实时结果一致；4) 单只股票每秒 1000 次更新时，特征计算延迟 p99 < 1ms（在本机测量，写出机器配置） | 可能需要 numpy（已作为 pandas/yfinance 的传递依赖存在，需核实） |
| M3 | `signals.py`，原计划第 6 节列出的检测器 | 1) 每个检测器都有构造好的正例和反例场景测试；2) 冷却和去重：同一信号在冷却期内不重复输出；3) 信号字段齐全（原计划第 6 节的清单）；4) MBP 数据下，撤单/幌骗类信号的置信度上限生效，措辞不含“操纵”“确认”；5) 所有阈值来自配置 | 无 |
| M4 | 回放评估框架：按信号统计后续 N 秒内中间价的走势、信号持续时间、误报率；记录实验配置和数据版本 | 1) 同一份数据、同一份配置跑两次，结果逐字节一致；2) 报告里注明数据是模拟还是真实；3) 有前视偏差的防护测试（故意用未来数据时测试会失败）| 待定（pyarrow/duckdb，需批准）|
| M5 | `microstructure` 节点 + 摘要注入 + 提示词规则 + Discord 格式 | 1) `level2.enabled: false` 或摘要缺失、过期时，现有流程输出不变；2) 发给 LLM 的微观结构内容每只股票不超过固定 token 预算；3) 模拟数据生成的消息带 `[SIMULATED]`；4) 提示词规则：证据不足时不下方向性结论（用固定样例测试提示词渲染，不调用真实模型）；5) 真实模型端到端测试需老板批准后才跑 | 无 |
| M6 | 仪表盘（是否做、用什么做，需老板决定） | 待定 | 待定 |
| M7 | ML 研究（需要真实历史数据） | 时间顺序切分、walk-forward、purge/embargo、和简单基线的对比；所有结论注明数据来源和时间段 | scikit-learn、lightgbm 等，需批准 |
| M8 | 加固：长时间运行、内存、断线恢复、日志 | 连续运行 1 个交易日无内存增长、断线后自动恢复（模拟断线测试） | 无 |

## 8. 技术风险与应对

| 风险 | 影响 | 应对 |
|---|---|---|
| 没有能负担得起、允许程序化使用的真实 L2 数据源 | 无法上线真实信号 | 数据源接口与供应商无关，M1-M4 全用模拟数据和回放完成；真实数据源只是后面加一个适配器 |
| 数据授权限制（非展示用途费、禁止存储或转发） | 录制或 Discord 转发可能违约 | 选定数据源前核对授权条款；Discord 里只发派生指标和结论，不转发原始盘口 |
| 模拟数据被误当作真实结果 | 错误决策 | `simulated` 字段从事件一路传到消息，测试强制检查 |
| MBP 数据无法确认撤单/幌骗 | 误报、措辞不当 | 置信度上限 + 固定措辞规则 + 测试 |
| Python 单进程吞吐不够 | 延迟升高、丢事件 | 先测量（M2 的性能验收）；股票数量少时不需要优化；不够时按股票拆分任务或进程 |
| 与现有定时任务并发（M5b） | 重复通知 | 不复用无锁的 `AlertStore`；所有触发进入同一个消费者，见 R6 |
| 盘口信号本身预测力弱 | 噪音通知 | M4 用回放先评估再接通知；默认阈值保守、冷却期长 |
| 时钟与时区 | 窗口计算错误 | 内部一律用 UTC 纳秒，只在展示时转成 `settings.timezone` |

## 9. 审查后修订（第 1 轮，回应 `docs/team/level2-m0/review.md`）

本节优先于前文。如果前文与本节冲突，以本节为准。

**R1 序号缺口与重新同步（审查第 1 条，已修复）。**
- 序号域：判重和缺口检测都以 `(provider, venue, channel)` 为单位，不按股票。数据源在 `SourceMeta` 里声明自己的序号是按股票还是按通道。
- 发现缺口后，该股票进入 `RESYNCING` 状态：暂停信号，并把之后到达的增量事件缓存起来（有上限，例如 10000 条或 5 秒）。
- 收到快照后，丢弃序号不大于快照序号的缓存，把其余的按顺序接上。如果第一条缓存的序号和快照序号接不上，就重新订阅；缓存溢出时也一样。
- 连接代数：每次重连会把 `connection_epoch` 加一。旧连接晚到的包直接丢弃并计数。
- 数据源没有序号时，降级处理：不做缺口检测，`DataQuality` 标记为 `no_sequence`，置信度上限下调。
- 恢复以后，受影响的滚动窗口全部清空，并且至少等一个最短窗口之后才重新输出信号。
- M1 验收用审查给的例子：快照到 100，收到 102，重新同步时收到 103，快照只覆盖到 102。重建后的每一步都要和真实盘口一致，静默期内不得输出信号。

**R2 价格精度（审查第 2 条，已修复）。**
- 每只股票有一个 `PriceScale`（例如 `tick = Decimal("0.0001")`），写在录制文件头里，回放时从文件头读取。
- 换算方式：`Decimal(str(price)) / tick`，结果必须是整数，否则拒绝这条事件并计入数据质量。不用浮点数先除再四舍五入。
- 美股 1 美元以下的股票最小价位是 0.0001，所以默认精度就用 0.0001。

**R3 过期数据（审查第 3 条，已修复）。**
- 消费端（LangGraph 节点）自己重新判断数据是否过期，依据是 `last_valid_book_ns`（最后一次有效盘口更新的时间），而不是摘要文件的写入时间。
- 盘口过期、正在重新同步或不可用时，**不输出任何盘口信号**，只在报告里写一句数据状态，价格流程照常进行。以前写的“只降低置信度”作废。
- 每个信号带 `expires_ns`，消费端丢弃已过期的信号。
- 事件时间：有交易所时间就用交易所时间；没有就用接收时间，并在 `DataQuality` 里标明。比窗口水位还晚到的事件丢弃并计数。
- 回放使用虚拟时钟，所有窗口都按事件时间计算。M1 验收：用 1 倍速、10 倍速和最快速回放同一份数据，特征结果完全相同；模拟停流 10 秒后，消费端判定为过期。

**R4 成交与撤单的归因（审查第 4 条，已修复）。**
- M1 到 M4 **只支持 MBP**。逐笔委托（MBO）重建以后另外设计接口，并单独批准。
- 盘口数量减少时分三类：`trade_consumed`（成交消耗）、`inferred_cancel`（推断撤单）、`unknown`（无法归因）。
- 归因按 `(venue, side, price)` 匹配成交，每笔成交的数量只能分配一次。分配不完的减少量，才记为推断撤单。
- 价位被更优报价挤出十档范围时，记为 `unknown`，不算撤单。
- 成交本身是事实，单独统计，不受归因结果影响。

**R5 配置兼容（审查第 5 条，已修复）。**
- M1 到 M4 不碰 `settings.py`，也不往 watchlist 里加新字段。`level2` 进程有自己独立的配置加载器，只读取 `config.yaml` 里的 `level2:` 段。
- 已核实（`settings.py:87-134`，2026-12-23）：`load_settings` 只读取自己认识的段，不检查未知的顶层键，所以加上 `level2:` 段不会影响现有程序。M1 补一条测试固定这个行为：配置里有 `level2:` 段时，`load_settings` 的结果不变。
- 按股票开关的配置延后到 M5，届时同步修改解析、校验、读写往返以及 parser 白名单，并补上对应测试。

**R6 投递与冷却（审查第 6 条，已修复）。**
- 检测状态和投递记录分开。检测器在信号持续存在期间不重复产生信号，依据是自己内存里的状态。
- 每个信号有稳定的 `event_id`，由 `(provider, venue, symbol, type, direction, onset_ns)` 哈希得到。
- 投递记录是新文件 `state/level2/delivered.json`，只由 LangGraph 进程写入。投递成功后才写入并开始冷却，失败的下次重试时用同一个 `event_id`。
- 冷却期按 `(symbol, type, direction)` 计算，重启后仍然有效。
- M5b 的即时触发不直接调用工作流，而是写一个请求文件，由运行 `run_loop` 的同一个进程串行处理，不会和定时检查同时跑。
- M5 验收补充以下测试：只有盘口信号时能正常投递；投递失败后重试；重启后冷却仍然生效；即时检查和定时检查重叠时只发一次。

**R7 模拟数据与回放隔离（审查第 7 条，已修复）。**
- 摘要增加 `run_mode` 字段，取值为 `live`、`replay` 或 `mock`。输出目录按运行模式隔离：`state/level2/<run_mode>/summary/`。LangGraph 只读 `live` 目录；以后如果要在模拟环境里测试，需要显式配置。
- `[SIMULATED]` 标记由确定性代码加到 Discord 的**每一段**消息上，不靠 LLM 生成，也不依赖消息被拆分以后的第一段。M5 验收里包括一条超过 2000 字、被拆成多段的模拟消息，以及模型调用失败后改发原始内容的情况。

**R8 录制文件不进 git（审查第 8 条，已修复）。**
- 已核实：`data/level2/...` 确实没有被忽略，`state/` 已经被忽略（`git check-ignore -v`，2026-12-23）。录制路径改为 `state/level2/recordings/`。M1 验收中加一条：用 `git check-ignore` 确认录制路径已被忽略。
- 录制默认关闭。接入真实数据源之前，先确认该数据源允许本地存储。

**R9 录制文件格式（审查第 9 条，已采纳）。**
- 文件第一行是文件头，包含 `format_version`、`provider`、`price_scale`、`run_mode` 和 `simulated`。
- 每个分区（一只股票一天）开头必须是一条快照。重新同步拿到的快照也写入录制文件，并标记 `kind: resync_snapshot`。
- 采用分段写入：先写 `*.jsonl.gz.partial`，关闭后再改名。读取时只读已完成的文件；`.partial` 文件需要显式恢复，遇到被截断的 gzip 文件明确报错。
- M1 验收补充：跨天分区、文件中途有重新同步快照、写入时被强制中断，三种情况都要测。

**R10 数据源能力检查（审查第 10 条，已采纳）。**
- `subscribe` 返回每只股票的结果：`SubscriptionResult(symbol, accepted, depth_granted, venues, reason)`。
- 数据源另外提供 `capabilities()`，说明最多支持几只股票、最多几档、是 MBP 还是 MBO。服务启动前先做检查。
- 实际拿到的档数少于配置时，摘要如实标出实际档数，依赖十档的特征直接不计算，不能当成十档来算。

**R11 里程碑范围（审查第 11 条，已采纳）。**
- M5a 只覆盖轮询那一刻仍然有效的信号。两次轮询之间出现又消失的短时信号，这一阶段不会通知，在 M5 验收说明里明确写出这一点。
- 风险检查和多来源融合：M5 先做确定性部分，包括冲突证据检测（例如盘口信号方向和价格走势相反）和弃权规则，并配单元测试。LLM 只负责措辞。
- M1 增加故障测试：用模拟数据源模拟断线、心跳超时和重连，验证指数退避和重新同步。
- M4 补充：交易成本假设、按市场状态分组（开盘 30 分钟、盘中、收盘前）、端到端延迟分布，以及信号证据和摘要内容是否一致的检查。
- M5 的 token 上限定为每只股票不超过 400 token。M8 的内存验收定为运行 6.5 小时后，常驻内存增长不超过 50MB，用 `tracemalloc` 加 RSS 采样测量。

## 10. 第 2 轮复查后的修订（回应 review.md 第 2 轮第 1、4、6、11 条）

本节优先于第 9 节。

**R1 补充：序号的作用范围由数据源声明。**
- `SourceMeta.sequence_scope` 取值为 `per_symbol` 或 `per_channel`，判重和缺口检测都按这个声明来选键：
  - `per_symbol` 时，键是 `(provider, venue, symbol)`。同一通道里的两只股票各自从 1 开始编号，互不影响。
  - `per_channel` 时，键是 `(provider, venue, channel)`。如果发现缺口但不知道缺的是哪只股票，就把这个通道里所有股票一起暂停、一起重新同步。
- 缓存里的事件逐条检查是否连续，不只检查第一条。中间任何一处断开，都重新订阅。
- M1 验收补充两个场景：同一通道的两只股票各自编号；共享编号时出现缺口，涉及的所有股票都暂停。

**R4 补充：先检查有没有足够证据，再推断撤单。**
- 只有同时满足以下条件，才把没对上成交的减少量记为推断撤单：成交流在这段时间内可用且没有缺口；这笔成交带有主动方向，或者能用当时的买一卖一价明确判断方向；该价位的场所与成交的场所一致。
- 任何一个条件不满足，减少量一律记为 `unknown`，不记为撤单。
- `DataQuality` 增加 `trade_coverage` 字段，用来说明当前是否满足推断条件。撤单类信号只在满足时才计算。

**R6 补充：发送失败后的重试由谁负责、什么时候重试。**
- 由同一个 LangGraph 消费者负责。发送失败的信号写入 `state/level2/delivered.json` 的待发列表，状态为 `pending`，并记录尝试次数。
- 每次运行（定时或即时）都先处理待发列表：信号还没过期就重试，最多 3 次；已经过期或次数用完，就标记为 `expired` 或 `failed`，不再发送，并写一条日志。
- 第一次发送失败后，在同一次运行里马上退避重试 1 次（间隔 5 秒），以应对轮询间隔比信号剩余有效期更长的情况。
- 验收补充：轮询间隔（60 秒）大于信号剩余有效期（30 秒）时，第一次失败后的立即重试能把信号发出去；全部失败时，信号过期后不会再发。

**R11 补充：WebSocket 验收放在哪个里程碑，M1 验收范围收窄。**
- WebSocket 传输要等选定真实数据源后，随对应的适配器一起实现和验收。IBKR 的 TWS API 走 TCP socket，不是 WebSocket，所以“WebSocket”这一项按实际协议执行。M1 只验收与传输方式无关的通用重连层，用一个本地假服务器来测：本机起一个 asyncio socket 服务，主动断开、停止发心跳，验证重连和重新同步。这样测试的是真实的网络连接路径，而不只是模拟数据源内部的断线。
- 第 9 节 R3 的 M1 验收改为只验三件事：虚拟时钟、盘口重建在不同倍速下结果一致、读取方能独立判断数据过期。特征结果的一致性放到 M2 验收，消费端节点放到 M5 验收。

按公司手册，复查最多两轮，这一轮修订不再送审。M1 方案会按第 9、10 节写验收标准，到时由 Codex 审查 M1 的代码。
