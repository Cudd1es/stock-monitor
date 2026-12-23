# M0 市场数据源可行性与 API 费用调研报告（仅美股）

- **对应交付物**：原计划第 13 节 交付物 2（数据源可行性报告）与交付物 7（API 费用估算部分）
- **调研范围**：仅美股（US Equities）。根据老板已确认的范围更新，加拿大/TSX 深度数据源不在本次调研与实施范围内。
- **查证日期**：2026-12-23
- **标注约定**：文中每项关键结论均标注以下状态之一：
  - `已核实`：已核对官方文档、定价页或交易所价目表（附来源 URL 与查证日期 `2026-12-23`）
  - `假设`：基于公开费率/规则推导的估算或前提条件
  - `未查到`：公开官方页面未给出明确数字或条款，严禁猜测
  - `未解决问题`：需老板确认账户现状、身份或预算偏好后方可拍板

---

## 一、核心结论摘要

1. **Wealthsimple 不可作为本项目数据源**（`已核实`，2026-12-23）：Wealthsimple Pro 仅在桌面网页端交易界面免费提供 Nasdaq Level 2 盘口展示，**没有官方公开行情或 Level 2 API**，且其服务条款明确禁止未经授权的自动化抓取与机器人访问；第三方逆向库均属非官方实现，不在考虑范围内。
2. **Alpaca 与 Massive（原 Polygon.io）均不提供美股 Level 2 订单簿**（`已核实`，2026-12-23）：两者的美股接口均只提供 Level 1（NBBO 最优买卖价与逐笔成交），其中 Alpaca 的 `orderbooks` 通道仅适用于加密货币。两者均无法满足美股微观结构深度分析需求。
3. **Databento 是历史订单簿研究最优解，但不适用于个人非专业用户的实时 Level 2**（`已核实`，2026-12-23）：其 `XNAS.ITCH` 提供 2018 年 5 月 1 日至今的 `MBP-10`（约 `$0.40/GB`）与完整逐笔 `MBO`（约 `$1.80/GB`），历史 T+1 数据无需交易所牌照且新用户送 `$125` 免费额度；但其 `$199/月` Standard 计划的免交易所牌照实时流仅覆盖衍生 L1（`EQUS.MINI`），实时 `XNAS.ITCH` 明确要求商业实体（business entity）签约，不向个人非专业用户开放。
4. **Interactive Brokers（IBKR）是目前个人非专业美股实时 Level 2 最透明的合规入口，但存在并发槽位陡增陷阱**（`已核实`，2026-12-23）：默认 100 条行情线最多仅支持 **3 只** 标的并发深度（单 Nasdaq TotalView-OpenView + EDS + L1 约 `$22.00/月`）；若无高净值/高佣金免费额度，要同时监控 **5 只** 美股深度，必须叠加 **5 个 Quote Booster（`$30 × 5 = $150/月`）**，总成本跳升至 `$172.00/月` 起，且 IBKR **不提供历史 Level 2 数据**。
5. **Nasdaq TotalView 官方直连仅面向机构/分发商**（`已核实`，2026-12-23）：官方价目表下内部/直接接入费高达 `$1,500–$3,422+/月`，直连非展示（Non-Display）按设备 `$396–$421+/月` 起步，个人必须通过授权分发商（如 IBKR、DTN IQFeed）接入，并高度关注 Display 与 Non-Display 合规边界。
6. **新增备选（美股）**：**DTN IQFeed**（支持 500 标的并发实时 L2，月费约 `$132–$155/月`，但无历史 L2 且原生为 Windows 客户端）与 **Moomoo OpenD / OpenAPI**（支持 macOS/Linux/Windows，满足条件可享低成本或免费 NYSE ArcaBook 60 档实时深度，但无历史 L2 且部分地区费率与自动化条款需账户内核实）。
7. **分阶段推荐**：M1–M4 采用 **`MockMarketDataProvider`（模拟数据）起步 + Databento 历史按量数据（优先用完 `$125` 免费额度）**；M5 实时阶段若老板已有 IBKR Pro 账户且接受先监控 3 只核心标的（如 MSFT、TSLA、SPY），首选 **IBKR TWS API（约 `$22–$33/月`）+ 自建录制落盘**。

---

## 二、8 维横向对比总表（6 家指定 + 2 家新增美股备选）

| 供应商 | 1. Level 2 可用性（MBP vs MBO） | 2. 美股交易所与标的覆盖 | 3. 实时 vs 延迟 | 4. 历史订单簿与回溯时长 | 5. WebSocket / REST 及协议 | 6. 订阅费用（USD，非专业口径） | 7. 速率与标的并发上限 | 8. 授权与使用限制要点 |
|---|---|---|---|---|---|---|---|---|
| **Wealthsimple** | 仅网页端 UI 提供 Nasdaq L2；**无官方 API**（`已核实`） | 网页端支持美股（Nasdaq L2）等，但无 API 可调用（`已核实`） | UI 为实时；API 不可用（`已核实`） | 无（`已核实`） | 无官方公开 API（`已核实`） | UI 免费；无 API 收费方案（`已核实`） | 不适用（无 API） | 服务条款严禁爬虫、自动化访问与数据抓取（`已核实`） |
| **Interactive Brokers (IBKR)** | 实时 **MBP / 分场所深度**（通常每侧 5–10 档，聚合或按场所，**无完整 MBO**，不含 odd-lot）（`已核实`） | 美股主要场所按订阅叠加：NASDAQ TotalView-OpenView、NYSE OpenBook、NYSE ArcaBook、Cboe BZX 等（`已核实`） | 实时（需付费订阅，无延迟 L2）（`已核实`） | **无历史 L2**（`reqHistoricalTicks` 仅含 L1 买卖价与成交）（`已核实`） | TWS API（本地 TCP Socket 经 TWS/IB Gateway）+ Client Portal Web API（WebSocket `sbd+` + REST）（`已核实`） | L1 A/B/C `$4.50` + TotalView `$16.50` + EDS `$1.00` = **`$22.00/月`**（单 Nasdaq）；加 ArcaBook `+$11`、OpenBook `+$25`；Booster `$30/包`（`已核实`） | 默认 100 线 = **最多 3 只 L2**；401–500 线 = 4 只；501–600 线 = **5 只**；上限 60 只；API 速率 `lines/2` req/s（`已核实`） | 需 IBKR Pro 账户；个人非专业自用，需勾选 EDS；严禁再分发；非专业 API 自动化监控需确认不触发 Non-Display 审查（`已核实`/`未解决问题`） |
| **Databento** | 完整 **MBO（L3 逐笔）** 与 **MBP-10（L2 十档）** + MBP-1（`已核实`） | 覆盖 45+ 美股交易所与 ATS（20,000+ 标的），含 `XNAS.ITCH`、`XNYS.PILLAR`、`ARCX.PILLAR`、`EQUS.MINI` 等（`已核实`） | 实时流 + 历史 T+1（`已核实`） | **极强**：`XNAS.ITCH` 回溯至 **2018-05-01**（8+ 年）（`已核实`） | 历史 HTTP REST/Batch API；实时为 **原生 TCP 二进制（DBN）**，官方提供 Python/Rust/C++ SDK，**非标准 WebSocket**（`已核实`） | 历史按量：`MBP-10` 约 `$0.40/GB`、`MBO` 约 `$1.80/GB`（送 `$125` 额度）；Standard `$199/月`、Plus `$1,750/月`、Unlimited `$4,000/月`（`已核实`） | 历史无硬性每分钟次数上限（超限 HTTP 429）；实时会话 Standard 10 并发、Plus/Unlimited 50 并发；标的数无硬性小额上限（`已核实`） | 历史 T+1 无需交易所牌照；**实时 `XNAS.ITCH` 仅限商业实体签约，不支持个人非专业**；`EQUS.MINI` 无牌照费但仅为 L1（`已核实`） |
| **Alpaca** | **美股无 L2**（仅 L1 NBBO 与成交）；`orderbooks` L2 仅限加密货币（`已核实`） | 美股：Basic 仅 IEX；Algo Trader Plus 覆盖全美 SIP（CTA/UTP）（`已核实`） | Basic 仅 IEX 实时（SIP 延迟 15 分钟）；Plus 为全美 SIP 实时（`已核实`） | 美股仅 L1 历史（2016 年起），**无美股历史 L2**（`已核实`） | 支持 REST 与 WebSocket（`alpaca-py` 等 SDK）（`已核实`） | Basic `$0/月`；Algo Trader Plus **`$99/月`**（高净值 Elite 账户可免）（`已核实`） | Basic：200 次/分 REST，WebSocket 最多 **30 标的**；Plus：10,000 次/分，WebSocket 标的无限（`已核实`） | 仅限个人非商业使用与个人算法交易；外部再分发需转 Broker API 商业计划（`已核实`） |
| **Massive（原 Polygon.io）** | **无 L2 / 无订单簿深度**（全资产全套餐均只提供 L1 NBBO + 逐笔成交带）（`已核实`） | 美股全市场（SIP 合并 NBBO 与各场所/TRF 成交）（`已核实`） | Basic 盘后；Starter/Developer 延迟 15 分钟；Advanced 实时（`已核实`） | 仅 L1 历史（2 至 20+ 年），**无历史 L2**（`已核实`） | 支持 REST、WebSocket 与 S3 Flat Files（`已核实`） | Basic `$0`；Starter `$29`；Developer `$79`；Advanced **`$199/月`**；Business 定制（起价约 `$2,499+/月`）（`已核实`） | Basic 5 次/分（无 WebSocket）；付费套餐 API 调用与流不限次（`已核实`） | 个人套餐严禁商业、企业内部系统或对外分发；非展示/商业用途须签 Business 协议（`已核实`） |
| **Nasdaq TotalView（直连与分发商）** | 完整 **MBO（L3 逐笔）**（TotalView-ITCH，含 NOII 集合竞价失衡）（`已核实`） | Nasdaq 撮合账本上的全美股（含 Nasdaq、NYSE 及区域上市股票在 Nasdaq 场所的挂单，不含其他交易所账本）（`已核实`） | 实时直连 + 历史 T+1（`已核实`） | Historical ITCH 提供 T+1 逐笔归档，但官方直购为商务询价，未公开统一定价与精确最远公开年份（`已核实`/`未查到`） | 直连经 **NCDS（Apache Kafka + REST，Python/Java SDK）** 或传统二进制组播/ITCH；无官方原生公开 WebSocket（`已核实`） | 经分发商非专业 Display `$15/月`、专业 Display `$80.50`（2025）/`$84.00`（2026）；MDS 非专业 `$60/月`；直连内部/外部/直连费 `$1,500–$4,359/月` + Non-Display `$396–$421+/设备/月`（`已核实`） | 机构级全市场流，受物理/云带宽与协议端口约束，无散户小额标的上限（`已核实`） | **严格区分 Display 与 Non-Display**：机器/程序自动处理且无人工盯盘即构成 Non-Display，商业/直连门槛极高（`已核实`） |
| **DTN IQFeed** `[新增备选]` | 实时 **MBP / Nasdaq Level II** 市场深度（官方说明为标准 Nasdaq L2 而非原始全宽逐笔 TotalView MBO）（`已核实`） | 美股主要交易所（NYSE、NASDAQ、NYSE MKT 等，含美股 L1 与 Nasdaq L2 深度）（`已核实`） | 实时（`已核实`） | **无历史 L2**（仅 180 天 L1 逐笔历史 + 11+ 年分钟线）（`已核实`） | 本地 TCP/IP Socket API（免费注册开发者文档），**无原生 WebSocket/REST**；原生面向 Windows，macOS 需虚拟机/兼容层（`已核实`） | Core Service **`$108.15/月`** + 一次性 `$50` 开户费 + Nasdaq L2 附加/交易所费（约 `$20–$24.15/月` 起，另加 L1 交易所费）（`已核实`） | 默认同时监听 **500 只标的**（可申请扩容）（`已核实`） | 非专业需声明无监管注册且非商业用途；本地客户端仅限个人软件接入，严禁再分发（`已核实`） |
| **Moomoo OpenD / OpenAPI** `[新增备选]` | 实时 **MBP 深度**（NYSE ArcaBook 最高 60 档；Nasdaq TotalView 视订阅提供深度）（`已核实`） | 美股（NYSE ArcaBook、NASDAQ TotalView 等，取决于账户权限）（`已核实`） | 实时（`已核实`） | **无历史 L2**（历史接口仅支持 K 线/L1 统计）（`已核实`） | 本地 OpenD 网关（支持 macOS/Linux/Windows）+ 官方 Python/Java/C++/JS SDK 推送与拉取，支持 WebSocket/API 推送（`已核实`） | OpenAPI 本身 `$0`；ArcaBook L2 达标账户通常免费（如美区 `$100+` 资产要求）；TotalView 促销期后官方固定月费 `未查到`（`已核实`/`未查到`） | 入口 IP 约 **100 次/分钟**；实时订阅按配额槽位计（具体免费/分层槽位上限因账户资产而异，`未查到` 统一固定值）（`已核实`/`未查到`） | 依赖券商开户实体（美国/加拿大等区域政策不同）；仅限个人账户权限内使用，非展示及本地存储条款 `未查到` 官方明细（`已核实`/`未查到`） |

---

## 三、各供应商 8 维详细评估

### 3.1 Wealthsimple（重点核查）

- **官方 API 结论（`已核实`，2026-12-23）**：**Wealthsimple 不提供任何官方支持的公开市场行情 API 或 Level 2 API。** Wealthsimple Pro 是面向桌面端浏览器的高级交易界面，其免费提供的 Nasdaq Level 2 仅限在官方网页端界面中人工查看；帮助中心明确说明 Wealthsimple Pro 不支持通过 API 连接（来源：[Wealthsimple Help Centre - Trade with Wealthsimple Pro](https://help.wealthsimple.com/hc/en-ca/articles/19665673801243-Trade-with-Wealthsimple-Pro)）。
- **关于第三方非官方库（`已核实`，2026-12-23）**：GitHub 上存在若干社区逆向工程封装的 Wealthsimple 非官方库，它们并非官方 API，不支持机构级/稳定 Level 2 流，且违反 Wealthsimple 服务条款（禁止未经授权使用机器人、爬虫或自动化程序抓取或数据挖掘平台内容），存在封号与合规风险，**严格排除在本项目范围之外**（来源：[Wealthsimple Terms of Use](https://www.wealthsimple.com/legal/terms)，[Wealthsimple AI Disclosure](https://www.wealthsimple.com/legal/ai-disclosure)）。

| 维度 | 评估内容与状态 |
|---|---|
| 1. Level 2 可用性 | 仅网页端 Wealthsimple Pro UI 提供免费 Nasdaq Level 2（显示挂单，不含隐藏单）；**无官方 API**（`已核实`，2026-12-23，[Wealthsimple Pro Help](https://help.wealthsimple.com/hc/en-ca/articles/19665673801243-Trade-with-Wealthsimple-Pro)）。 |
| 2. 交易所与标的覆盖 | 网页端涵盖美股（含 Nasdaq L2），但不对外部程序开放（`已核实`，2026-12-23）。 |
| 3. 实时 vs 延迟 | UI 端为实时报价与盘口；API 端不可用（`已核实`，2026-12-23）。 |
| 4. 历史订单簿 | 无（`已核实`，2026-12-23）。 |
| 5. WebSocket / REST | 无官方公开开发者门户或 OpenAPI；账户资产数据仅通过 Plaid/Flinks/SnapTrade 等聚合商读取，且不包含 L2 行情（`已核实`，2026-12-23）。 |
| 6. 订阅费用 | Wealthsimple Pro 网页端 L2 对用户免费（`$0`）；无付费 API 套餐（`已核实`，2026-12-23）。 |
| 7. 速率与标的上限 | 不适用（无 API）。 |
| 8. 授权与使用限制 | 服务条款明文禁止未经授权的 copy、scrape、crawl、data-mine 或自动化机器人交互（`已核实`，2026-12-23，[Wealthsimple Terms of Use](https://www.wealthsimple.com/legal/terms)）。 |

---

### 3.2 Interactive Brokers（IBKR：TWS API 与 Client Portal Web API）

IBKR 将交易所市场数据费用零加价透传给客户，是目前个人非专业开发者接入美股实时 Level 2 文档最完整、合规路径最清晰的券商之一，但其 **并发深度槽位限制** 与 **无历史 L2** 是必须提前纳入架构设计的硬约束。

| 维度 | 评估内容与状态 |
|---|---|
| 1. Level 2 可用性 | 提供 **MBP / 分场所市场深度**（`EClient.reqMktDepth` 支持 `isSmartDepth=True` 跨场所聚合或 `False` 单场所直连，常规返回每侧 5–10 档，依交易所与 `numRows` 参数而定）。**不提供完整逐笔 MBO（Level 3）**，且 API 深度流过滤掉了零股（odd-lot）委托（`已核实`，2026-12-23，[IBKR TWS API Market Depth](https://interactivebrokers.github.io/tws-api/market_depth.html)）。 |
| 2. 交易所与标的覆盖 | 覆盖美股核心流动性场所，需按交易所分别订阅：NASDAQ TotalView-OpenView（含 NASDAQ、BX、PSX）、NYSE OpenBook、NYSE ArcaBook、Cboe BZX Depth 等；不支持组合/价差合约的深度请求（`已核实`，2026-12-23，[IBKR Market Data Pricing](https://www.interactivebrokers.com/en/pricing/market-data.php)）。 |
| 3. 实时 vs 延迟 | Level 2 仅提供实时订阅，不提供免费或延迟 Level 2（`已核实`，2026-12-23）。 |
| 4. 历史订单簿 | **不提供历史 Level 2 订单簿。** `reqHistoricalTicks` 最高粒度仅为历史逐笔成交（`Trades`）、最优买卖价（`Bid_Ask` L1）与中间价（`Midpoint`）（`已核实`，2026-12-23，[IBKR API Docs](https://www.interactivebrokers.com/docs/api/fern-docs/slug/docs%2Ftws-api%2Fdoc%2Fintroduction)）。 |
| 5. WebSocket / REST | 双通道均支持深度：（1）**TWS API**：通过本地运行 TWS 或无界面 IB Gateway 建立原生 TCP Socket，调用 `reqMktDepth`，稳定性与低延迟最优；（2）**Client Portal Web API**：支持 REST 及 WebSocket 推送 BookTrader 价格梯（主题格式 `sbd+acctId+conid+exchange`），但高吞吐连续深度流官方实践仍偏向 TWS API（`已核实`，2026-12-23，[IBKR TWS API Market Depth](https://interactivebrokers.github.io/tws-api/market_depth.html)）。 |
| 6. 订阅费用（USD） | 需 **IBKR Pro** 账户（IBKR Lite 不支持完整 API 深度流）。非专业月费（`已核实`，2026-12-23，[IBKR Market Data Pricing](https://www.interactivebrokers.com/en/pricing/market-data.php)）：<br>- **前置美股 L1 必选**：Network A（NYSE）`$1.50` + Network B（Arca/BATS/IEX/区域）`$1.50` + Network C（NASDAQ）`$1.50` = **`$4.50/月`**（API 拉取美股深度要求同时具备三网 L1）。<br>- **NASDAQ TotalView-OpenView (L1, L2)**：非专业 **`$16.50/月`**（专业约 `$76.00/月`）。<br>- **NASDAQ TotalView-OpenView EDS（API 必选附加项）**：非专业约 **`$1.00/月`**（不订 EDS 会被网关拦截无法通过 API 接收 Nasdaq 深度）。<br>- **NYSE ArcaBook (L1, L2)**：非专业 **`$11.00/月`**。<br>- **NYSE OpenBook (L2)**：非专业 **`$25.00/月`**（专业约 `$60.00/月`）。<br>- **Cboe BZX Depth of Book**：非专业约 **`$10.00/月`**。<br>- **Quote Booster 扩容包**：**`$30.00/月/包`**（最多买 10 包）。 |
| 7. 速率与标的并发上限 | **关键约束——同时深度标的上限按账户行情线（Market Data Lines）阶梯计算**（`已核实`，2026-12-23，[IBKR Market Data Pricing](https://www.interactivebrokers.com/en/pricing/market-data.php)）：<br>- 行情线免费额度 = `max(100, 月美元佣金 / 8, floor(美元净值 * 100 / 1,000,000))`。<br>- 并发深度配额表：**100 线（0 Booster）-> 3 只**；101–200 线（1 Booster）-> 3 只；201–300 线（2 Booster）-> 3 只；301–400 线（3 Booster）-> 3 只；**401–500 线（4 Booster）-> 4 只**；**501–600 线（5 Booster）-> 5 只**；全局硬上限 **60 只**。<br>- 请求速率限制：`Max Market Data Lines / 2` 次/秒（默认 100 线即 50 次/秒），超限触发 Error 100 或断连。 |
| 8. 授权与使用限制 | 需认证个人非专业（Non-Professional）身份；仅限个人投资与研究使用，严禁对外再分发。通过 TWS API 消费 Nasdaq 数据须加订 EDS。对于无界面常驻进程自动提取信号（只读不下单），在 IBKR 个人账户实际合规审查中通常走非专业 API + EDS，但交易所对 Non-Display 的严格解释仍构成潜在合规灰区，需在订阅问卷中如实申报（`已核实`/`未解决问题`，2026-12-23）。 |

---

### 3.3 Databento

Databento 是面向现代量化研究与基础设施的直连交易所数据平台，对本项目最大的价值在于 **极低门槛、最高精度的历史 `MBO` / `MBP-10` 数据**；但在 **个人非专业实时 Level 2** 方面存在明确的交易所商业实体门槛。

| 维度 | 评估内容与状态 |
|---|---|
| 1. Level 2 可用性 | 同时提供完整 **MBO（Level 3 逐笔委托，含每一笔新增/修改/撤单/成交及主动方向）** 与 **MBP-10（Level 2 前十档聚合）**，以及 MBP-1、Trades、Imbalances（NOII）等（`已核实`，2026-12-23，[Databento XNAS.ITCH](https://databento.com/datasets/XNAS.ITCH)）。 |
| 2. 交易所与标的覆盖 | 覆盖 45+ 美股交易所与 ATS、20,000+ 标的。核心直连深度集包括 `XNAS.ITCH`（Nasdaq TotalView-ITCH）、`XNYS.PILLAR`（NYSE Integrated）、`ARCX.PILLAR`（NYSE Arca）等；另有衍生低成本 L1 合并集 `EQUS.MINI`（`已核实`，2026-12-23，[Databento Pricing](https://databento.com/pricing)）。 |
| 3. 实时 vs 延迟 | 实时流需包月订阅计划；历史数据按 T+1 开放按量下载（usage-based 实时美股已停用）（`已核实`，2026-12-23，[Databento Pricing](https://databento.com/pricing)）。 |
| 4. 历史订单簿 | **行业顶尖**：`XNAS.ITCH` 完整历史自 **2018-05-01** 起（8+ 年），支持按标的、时间段和 Schema 精准切片，通过 `client.metadata.get_cost()` 下载前零成本试算费用（`已核实`，2026-12-23，[Databento XNAS.ITCH](https://databento.com/datasets/XNAS.ITCH)）。 |
| 5. WebSocket / REST | 历史数据提供 **HTTP REST / Batch API**；实时流**不使用标准 WebSocket**，而是采用低开销 **原生 TCP Socket + DBN 二进制编码**，提供官方 Python（`databento`）、Rust、C++ SDK（`已核实`，2026-12-23，[Databento Pricing](https://databento.com/pricing)）。 |
| 6. 订阅费用（USD） | 分为按量历史与包月订阅（`已核实`，2026-12-23，[Databento Pricing](https://databento.com/pricing)）：<br>- **Usage-Based（纯历史按量）**：月固定费 `$0`，按未压缩 DBN 体积计费——`XNAS.ITCH` `MBP-10` 约 **`$0.40/GB`**，`MBO` 约 **`$1.80/GB`**（转 CSV/JSON 不另收费）；**新注册送 `$125` 免费额度**。<br>- **Standard 计划**：**`$199/月`**（含免牌照实时流如 `EQUS.MINI`、8+ 年 L0 历史、1 年 L1 历史、最近 **1 个月** L2/L3 历史）。<br>- **Plus 计划**：**`$1,750/月`**（年付合约，含增强实时与外部分发能力）。<br>- **Unlimited 计划**：**`$4,000/月`**（含 8+ 年全 Schema 历史与企业级连接）。<br>- **交易所实时牌照费**：直连深度流（如实时 `XNAS.ITCH`）由 Databento 作为 Vendor of Record 原价透传 Nasdaq 商业牌照费（内部/非展示月费可达 `$1,690+` 乃至更高）。 |
| 7. 速率与标的并发上限 | 历史 API 无固定每分钟极小调用上限（批量大文件走 Batch API，超限返回 HTTP 429）；实时会话并发上限：**Usage/Standard 10 路**，**Plus/Unlimited 50 路**（每数据集每团队）；单会话订阅标的数量无小额硬上限（受本地带宽与吞吐限制）（`已核实`，2026-12-23）。 |
| 8. 授权与使用限制 | **历史 T+1 数据无需交易所实时牌照，个人可直接下载、本地存储用于研究与回测**；但**实时 `XNAS.ITCH` 受 Nasdaq 政策限制，仅限拥有商业实体（business entity）的商业客户签约，不向个人非专业用户开放**。实时 `EQUS.MINI` 对个人免牌照费但仅为 L1（`已核实`，2026-12-23，[Databento XNAS.ITCH](https://databento.com/datasets/XNAS.ITCH)）。关于 Standard `$199/月` 内是否包含除 `XNAS.ITCH` 外的其他美股小众交易所（如 MEMX/IEX）个人免商业实体实时 L2，公开页面未给出静态清单，需在 Portal 开通问卷中按个人身份逐一校验（`未查到`）。 |

---

### 3.4 Alpaca

Alpaca 面向个人算法交易开发者，API 体验极佳，但**不提供美股 Level 2 订单簿数据**，因此不能用于本项目核心深度分析。

| 维度 | 评估内容与状态 |
|---|---|
| 1. Level 2 可用性 | **美股不支持 Level 2。** 美股仅提供 L1（Trades、NBBO Quotes、Bars）；其 WebSocket `orderbooks` 与 REST `/v1beta3/crypto/{loc}/latest/orderbooks` 深度接口**仅适用于加密货币**（`已核实`，2026-12-23，[Alpaca Market Data API](https://docs.alpaca.markets/docs/about-market-data-api)）。 |
| 2. 交易所与标的覆盖 | 美股：Basic 免费版实时仅限 **IEX 单一交易所**；Algo Trader Plus 覆盖全美股 **SIP（CTA + UTP）** 及 OPRA 期权（`已核实`，2026-12-23）。 |
| 3. 实时 vs 延迟 | Basic 版仅 IEX 实时，全市场 SIP 历史/近期数据延迟 15 分钟；Algo Trader Plus 为全美 SIP 实时无延迟（`已核实`，2026-12-23）。 |
| 4. 历史订单簿 | 美股历史自 2016 年起仅含 L1 报价、成交与 K 线，**无美股历史订单簿**（`已核实`，2026-12-23）。 |
| 5. WebSocket / REST | 原生支持 REST（`data.alpaca.markets`）与 WebSocket（`stream.data.alpaca.markets/v2/sip`），官方提供 `alpaca-py` 等 SDK（`已核实`，2026-12-23）。 |
| 6. 订阅费用（USD） | **Basic**：`$0/月`；**Algo Trader Plus**：**`$99/月`**（满足 Elite 高净值门槛如 `$100k+` 净入金可免）（`已核实`，2026-12-23）。 |
| 7. 速率与标的并发上限 | Basic：历史 API 200 次/分钟，实时 WebSocket 最多 **30 只标的**；Algo Trader Plus：10,000 次/分钟，实时 WebSocket 标的数量无上限（`已核实`，2026-12-23）。 |
| 8. 授权与使用限制 | 个人套餐仅限个人非商业算法交易与研究；对外再分发或多用户商用需转 Alpaca Broker API 商业数据方案（`已核实`，2026-12-23）。 |

---

### 3.5 Massive（原 Polygon.io）

Polygon.io 已正式更名为 **Massive（`massive.com`）**。其官方文档明确确认**不提供任何资产的 Level 2 订单簿深度**，因此同样不适合作为本项目的 Level 2 数据源。

| 维度 | 评估内容与状态 |
|---|---|
| 1. Level 2 可用性 | **明确不支持 Level 2 或 Level 3 订单簿深度**（股票、期权、外汇、加密均无）。仅提供全美合并 **NBBO（L1 最优买卖价）** 与逐笔成交带（含交易所/TRF 标识）（`已核实`，2026-12-23，[Massive Pricing](https://massive.com/pricing)）。 |
| 2. 交易所与标的覆盖 | 覆盖全美股市场（SIP 合并 NBBO 与全部美股成交场所）（`已核实`，2026-12-23）。 |
| 3. 实时 vs 延迟 | Basic 仅盘后数据；Starter 与 Developer 延迟 15 分钟；Advanced 提供实时数据（`已核实`，2026-12-23）。 |
| 4. 历史订单簿 | 仅提供 L1 历史（Basic 2 年、Starter 5 年、Developer 10 年、Advanced 20+ 年），**无历史 Level 2 订单簿**（`已核实`，2026-12-23）。 |
| 5. WebSocket / REST | 支持 REST、WebSocket（Starter 及以上含流，Advanced 为实时）与 S3 Flat Files 批量下载（`已核实`，2026-12-23）。 |
| 6. 订阅费用（USD） | 个人非专业美股套餐（`已核实`，2026-12-23，[Massive Pricing](https://massive.com/pricing)）：<br>- **Stocks Basic**：`$0/月`<br>- **Stocks Starter**：`$29/月`<br>- **Stocks Developer**：`$79/月`<br>- **Stocks Advanced**：**`$199/月`**<br>- **Stocks Business**：定制报价（公开参考约 `$2,499+/月` 起）。 |
| 7. 速率与标的并发上限 | Basic 限 5 次 API 调用/分钟且无 WebSocket；付费套餐（Starter/Developer/Advanced）官方标注 API 调用不限次，WebSocket 连续推流无严格频率节流（`已核实`，2026-12-23）。 |
| 8. 授权与使用限制 | 个人套餐（`$0–$199/月`）严格限定为个人非专业用途；用于企业、商业应用、对外展示或商业自动化非展示系统均须签 Business 协议（`已核实`，2026-12-23）。 |

---

### 3.6 Nasdaq TotalView（官方直连 vs 分发商接入）

Nasdaq TotalView 是美股流动性最深的单交易所完整逐笔订单簿（涵盖所有 Nasdaq、NYSE 及区域上市股票在 Nasdaq 交易所内的每一笔展示挂单），但**官方直连面向机构，个人必须通过授权分发商接入**。

| 维度 | 评估内容与状态 |
|---|---|
| 1. Level 2 可用性 | 完整 **MBO（Level 3 逐笔订单簿）**，通过 TotalView-ITCH 协议推送每一价位上的每一笔公开挂单及开盘/收盘/停牌集合竞价失衡数据（NOII）。经不同分发商二次封装后可能降级为 MBP 聚合档位（如 IBKR）（`已核实`，2026-12-23，[Nasdaq Trader US Equities Price List](https://www.nasdaqtrader.com/Trader.aspx?id=DPUSdata)）。 |
| 2. 交易所与标的覆盖 | 覆盖所有在 Nasdaq 账本交易的美股（Tape A/B/C，即 Nasdaq、NYSE 及区域上市股票），但**仅反映 Nasdaq 单一场所的挂单**，不包含 NYSE OpenBook、NYSE Arca、Cboe 等其他场所的深度（`已核实`，2026-12-23）。 |
| 3. 实时 vs 延迟 | 实时直连流 + T+1 历史文件（`已核实`，2026-12-23）。 |
| 4. 历史订单簿 | 官方提供 **Historical ITCH**（T+1 完整逐笔归档，FTP/网页下载），但公开价目表未列明个人固定零售价，需向 Nasdaq Global Data Products 商务询价或经授权历史数据商（如 Databento）采购（`已核实`/`未查到` 直购零售价，2026-12-23，[Nasdaq Trader](https://www.nasdaqtrader.com)）。 |
| 5. WebSocket / REST | 官方现代云接入为 **Nasdaq Cloud Data Service（NCDS）**，部署在 AWS，实时流采用 **Apache Kafka（TLS + OAuth2，提供官方 Python/Java SDK）**，参考/点查询提供 **REST API**，不原生对外暴露公共 WebSocket；传统直连为机房组播二进制 ITCH（`已核实`，2026-12-23）。 |
| 6. 订阅费用（USD） | 依据 Nasdaq U.S. Equities 官方价目表（2025/2026 费率，`已核实`，2026-12-23，[Nasdaq Trader US Equities Price List](https://www.nasdaqtrader.com/Trader.aspx?id=DPUSdata)）：<br>- **Display（人工看盘，经分发商）**：非专业 **`$15.00/人/月`**；专业 **`$80.50/人/月`（2025） / `$84.00/人/月`（2026）**。<br>- **Managed Data Solution（MDS，半受控/API 分发框架）**：非专业内部用户 **`$60.00/人/月`**（分发商另缴 MDS 牌照费 `$2,640`（2025）/`$2,750`（2026）/月）。<br>- **Non-Display（直连自动程序/算法）**：1–39 订阅者约 **`$396–$421/订阅者/月`**（2026 档约 `$412–$421`）；40–99 订阅者约 `$15,840–$16,863/月`；250+ 或企业打包封顶 `$75,000/月`。<br>- **机构基础分发/接入费（直连必缴）**：内部分发费约 `$1,500–$1,743/月`、外部分发费约 `$4,020–$4,359/月`、Direct Access 费约 `$3,190–$3,422/月`、月管理费 `$100/月`。 |
| 7. 速率与标的并发上限 | 官方直连推送全市场实时消息流，无小额标的上限，吞吐受 Kafka 消费者/网络带宽限制（`已核实`，2026-12-23）。 |
| 8. 授权与使用限制 | **最关键风险点——Non-Display 定义**：Nasdaq 全球数据政策将任何由机器或自动化设备接入、未经自然人视觉浏览屏幕的使用（含算法信号提取、风控、量化分析）定义为 **Non-Display**；个人非专业身份仅在“自然人自用、无监管注册、非商业机构”前提下适用，通过合规分发商（如 IBKR + EDS 或 IQFeed）获取个人权限远比直连可行，严禁对外再分发（`已核实`，2026-12-23，[Nasdaq Trader](https://www.nasdaqtrader.com)）。 |

---

### 3.7 `[新增备选]` DTN IQFeed（美股高频实时多标的备选）

加入理由：当同时监控的美股深度超过 3 只（例如 5–50 只）时，IBKR 因 Quote Booster 阶梯费用迅速膨胀，而 **DTN IQFeed** 标配 **500 标的并发监听**，是北美个人量化圈成熟的纯数据 API 备选。

| 维度 | 评估内容与状态 |
|---|---|
| 1. Level 2 可用性 | 提供实时 **Nasdaq Level II / Market Depth**（聚合/标准 L2 深度，官方明确说明为标准 Nasdaq L2 而非原始全宽逐笔 TotalView MBO）（`已核实`，2026-12-23，[DTN IQFeed](https://www.iqfeed.net)）。 |
| 2. 交易所与标的覆盖 | 覆盖美股主要交易所（NYSE、NASDAQ、NYSE MKT 等）（`已核实`，2026-12-23）。 |
| 3. 实时 vs 延迟 | 实时逐笔流（`已核实`，2026-12-23）。 |
| 4. 历史订单簿 | **明确不提供历史 Level 2 / 市场深度。** 历史回填仅覆盖 180 个自然日的 L1 逐笔成交/报价、11+ 年分钟线（2007 年 5 月起）与 80+ 年日线（`已核实`，2026-12-23，[DTN IQFeed](https://www.iqfeed.net)）。 |
| 5. WebSocket / REST | **无原生 WebSocket/REST**；通过本地客户端暴露 **TCP/IP Socket API**（免费注册开发者文档）。**架构注意**：客户端原生为 **Windows**，在 macOS/Linux 上运行通常需借助虚拟机（Parallels/Boot Camp）或 Wine 兼容层（`已核实`，2026-12-23）。 |
| 6. 订阅费用（USD） | 非专业口径（`已核实`，2026-12-23，[DTN IQFeed](https://www.iqfeed.net)）：<br>- **Core Service 基础月费**：**`$108.15/月`** + 一次性开户费 **`$50.00`**。<br>- **Nasdaq Level II 市场深度**：附加费 `$20.00/月` 与/或深度附加费 `$24.15/月`（官方公开页分别列示基础附加费与交易所附加费，确切非专业结账叠加总价及美股 L1 必选交易所费合并额 `未查到` 完整购物车清单，保守估算深度总月费约 `$132–$155/月`）。 |
| 7. 速率与标的并发上限 | 默认同时监听 **500 只标的**（远高于 IBKR 默认的 3 只深度上限），可向 DTN 申请更高配额（`已核实`，2026-12-23）。 |
| 8. 授权与使用限制 | 非专业费率要求不得在 FINRA/SEC/CFTC 等监管机构注册，且仅限个人非商业使用；禁止使用企业邮箱注册（否则自动触发专业费率）；禁止再分发（`已核实`，2026-12-23）。 |

---

### 3.8 `[新增备选]` Moomoo OpenD / OpenAPI（低成本美股实时深度备选）

加入理由：支持 macOS/Linux/Windows 本地网关与 Python SDK，且其美股 **NYSE ArcaBook（最高 60 档）** 对达标零售账户常年免数据费，具备作为极低成本实时补充源的潜力，但透明度与合规细则弱于 IBKR。

| 维度 | 评估内容与状态 |
|---|---|
| 1. Level 2 可用性 | 实时 **MBP 深度**（`get_order_book` 与实时推送）：NYSE ArcaBook 支持最高 **60 档**聚合买卖盘；亦集成 Nasdaq TotalView 深度（`已核实`，2026-12-23，[Moomoo OpenAPI](https://openapi.moomoo.com)）。 |
| 2. 交易所与标的覆盖 | 美股（NYSE ArcaBook、NASDAQ TotalView 等，取决于账户区域与行情权限）（`已核实`，2026-12-23）。 |
| 3. 实时 vs 延迟 | 实时推送与快照（`已核实`，2026-12-23）。 |
| 4. 历史订单簿 | **不提供历史 Level 2 订单簿**（历史接口仅限 K 线与基础统计，且受 7 天滚动历史配额槽位约束）（`已核实`，2026-12-23）。 |
| 5. WebSocket / REST | 本地运行 **OpenD 守护进程**（支持 macOS、Linux、Windows），通过官方 Python（`moomoo`）/Java/C++/JS SDK 进行推送订阅或 HTTP/WebSocket API 访问（`已核实`，2026-12-23）。 |
| 6. 订阅费用（USD） | OpenAPI SDK 本身 **`$0`**；NYSE ArcaBook L2 在美区通常要求 `$100+` 资产或基础活跃度即可免费；Nasdaq TotalView 常以限时促销形式赠送，**促销结束后的固定月费标准及不同开户实体（如美区 vs 加区）精确费率 `未查到`**（`已核实`/`未查到`，2026-12-23）。 |
| 7. 速率与标的并发上限 | 单 IP 入口频率约 **100 次/分钟**；实时订阅按独立订阅配额槽位计，具体不同资产等级对应的并发槽位上限 `未查到` 统一公开表（`已核实`/`未查到`，2026-12-23）。 |
| 8. 授权与使用限制 | 需开立 Moomoo 券商账户；不同国家实体（Moomoo US、Moomoo Canada 等）行情权益差异较大；关于通过 OpenD 长期录制本地落盘以及 Non-Display 自动化监控的精确法律条款 `未查到` 公开全文，需在账户协议中核实（`未查到`，2026-12-23）。 |

---

## 四、月度 API 费用场景估算（USD，交付物 7 API 部分）

所有估算均基于 **个人非专业身份（Non-Professional）、仅美股** 口径。凡涉及数据体积与组合估算之处均明确标注 `假设`。

### 场景 (a)：5 只美股实时 Level 2 深度（个人非专业用途）

| 方案 | 费用构成拆解（USD/月） | 月度总计（USD） | 状态与核心限制 |
|---|---|---|---|
| **IBKR（严格 5 只并发，无免费额度）** | 美股 L1 A/B/C `$4.50` + Nasdaq TotalView-OpenView `$16.50` + EDS `$1.00` + **5 个 Quote Booster（`$30 × 5 = $150.00`）** | **`$172.00/月`**（单 Nasdaq 盘口）<br>`$183.00/月`（加 ArcaBook）<br>`$208.00/月`（加 ArcaBook + OpenBook） | `已核实` 费率与配额表；`假设` 账户无 500+ 行情线免费额度（若净值/佣金达标可减免 Booster）。 |
| **IBKR（降级对照：仅监控 3 只标的）** | 美股 L1 A/B/C `$4.50` + Nasdaq TotalView-OpenView `$16.50` + EDS `$1.00` + 0 Booster | **`$22.00/月`**（单 Nasdaq 盘口）<br>`$33.00/月`（加 ArcaBook） | `已核实`；**若从 5 只缩减到 3 只（如 MSFT、TSLA、SPY），每月立省 `$150`**，性价比极高。 |
| **DTN IQFeed** `[新增备选]` | Core Service `$108.15` + Nasdaq L2 深度附加/交易所费（约 `$20–$24.15+`）+ L1 交易所费（一次性开户 `$50` 未计入月费） | **约 `$132–$155/月`**（首月另加 `$50` 开户费） | Core 与 L2 附加费 `已核实`；L1 合并购物车总价 `假设`/`未查到` 完整明细；需解决 Windows 运行环境。 |
| **Moomoo OpenD** `[新增备选]` | OpenAPI `$0` + NYSE ArcaBook L2（达标账户 `$0`）；Nasdaq TotalView 促销后价格 `未查到` | **`$0/月`（仅 ArcaBook，达标前提）**；含 TotalView `未查到` | ArcaBook 免费条件 `已核实`（美区参考）；跨地区适用性与自动化条款 `未解决问题`。 |
| **Databento** | Standard `$199/月` 实时仅含 L1（`EQUS.MINI`）；实时 `XNAS.ITCH` 不对个人非专业开放 | **不适用于个人实时 L2** | `已核实`（商业实体硬门槛）。 |
| **Alpaca / Massive / Wealthsimple / Nasdaq 直连** | Alpaca 与 Massive 无美股 L2；Wealthsimple 无 API；Nasdaq 直连机构费 `$1,500–$3,422+/月` 起 | **不可行 / 超出个人预算** | `已核实`。 |

---

### 场景 (b)：场景 (a) 实时 5 只美股 + 1 个月历史深度数据用于研究/回测

由于 IBKR、IQFeed 与 Moomoo **均不提供历史 Level 2 订单簿**，必须采用 **“实时源 + Databento 历史按量付费”** 的混合架构：

1. **历史部分：Databento `XNAS.ITCH`（5 只高活跃美股 × 1 个月 / 约 21 个交易日）**
   - 已知全市场（20,000+ 标的）`XNAS.ITCH` 单日未压缩 DBN 体积参考：`MBP-10` 约 `140–250 GB/天`，`MBO` 约数百 GB 至 `1 TB+/天`；单价 `MBP-10` 约 `$0.40/GB`、`MBO` 约 `$1.80/GB`（`已核实`，2026-12-23）。
   - `假设`：5 只高流动性大盘股（如 MSFT、TSLA、SPY、NVDA、AAPL）合计约占全市场消息量的 `3%–8%`（精确费用必须在下载前调用 `client.metadata.get_cost()` 核实）：
     - **`MBP-10`（1 个月，5 只标的）**：估算体积约 `90–420 GB` -> 毛费用约 **`$36–$168`**（一次性）。使用新用户 **`$125` 免费额度** 抵扣后，首月实际自付约 **`$0–$43`**。
     - **`MBO`（1 个月，5 只标的）**：估算体积约 `200–1,000 GB` -> 毛费用约 **`$360–$1,800`**（一次性，抵扣 `$125` 后约 `$235–$1,675`）。若需大体积 1 个月 L2/L3 历史，也可评估临时开通 1 个月 Databento Standard（`$199/月`，包含最近 1 个月 L2/L3 历史权限，但需在 Portal 确认该档位批量下载额度与是否允许按月取消，`未查到` 详尽下载上限细则）。
2. **场景 (b) 合计估算（以推荐的 `MBP-10` 历史为主）**：
   - **IBKR（5 标的实时 `$172`）+ Databento 历史 `MBP-10`**：首月约 **`$172–$215`**（抵扣 `$125` 免费额度后）；次月起不再购买历史并依赖自录数据，回到 **`$172/月`**（`假设`）。
   - **IBKR（3 标的实时对照 `$22`）+ Databento 历史 `MBP-10`**：首月约 **`$22–$65`**；次月起回到 **`$22/月`**（`假设`）。
   - **DTN IQFeed（5 标的实时 `~$132–$155`）+ Databento 历史 `MBP-10`**：首月约 **`$182–$248`**（含 IQFeed 一次性 `$50` 开户费及免费额度抵扣后历史费）；次月起约 **`$132–$155/月`**（`假设`）。

---

### 场景 (c)：最便宜可行的纯研究路径（仅历史数据，无实时流）

- **推荐方案**：**Databento Usage-Based（Pay-As-You-Go）历史 `XNAS.ITCH`**
- **月固定订阅费**：**`$0/月`**（无需任何券商账户、无需交易所实时牌照、无需商业实体）（`已核实`，2026-12-23）。
- **分阶段一次性支出（`假设`，下载前用 `client.metadata.get_cost()` 确认）**：
  - **验证期（1–5 个交易日 × 3–5 只美股，`MBP-10` + 少量 `MBO` 样本）**：约 `5–30 GB`，费用约 `$2–$30`，**完全在 `$125` 新户免费额度内 -> 实际支出 `$0`**。
  - **扩展期（完整 1 个月 × 5 只美股，`MBP-10`）**：估算 `$36–$168`，抵扣 `$125` 免费额度后 -> **实际支出约 `$0–$43`**。
  - **深度特征验证（例如 3–5 个交易日 `MBO` 用于验证逐笔撤单/幌骗算法）**：估算 `30–150 GB`，约 `$54–$270`，配合免费额度可将初期现金支出控制在几十至百余美元以内。

---

## 五、分阶段选型建议

### 5.1 是否应从模拟数据起步？——结论：必须从模拟数据起步

建议在 **M1（采集与账本重建）、M2（确定性特征工程）、M3（规则信号检测）** 全程以 **`MockMarketDataProvider`** 起步，理由如下：

1. **零费用验证抽象层**：在老板未最终确认实盘预算与券商账户前，先基于统一 `MarketDataProvider` 接口完成异步流、快照+增量同步、序列号断层检测、去重与过期数据检测，避免被任何单一供应商协议绑死。
2. **极端微观结构边界可 100% 复现**：大单墙突然出现/撤单、流动性真空、价差骤扩、乱序消息、断线重连等场景在真实市场中随机出现，无法作为单元测试基准；模拟生成器能精确构造边界条件并校验数学公式正确性。
3. **强制践行能力分级设计**：模拟数据可同时生成 `MBP`（仅价位汇总）和 `MBO`（含 `order_id` 逐笔事件）两套流，从第一天就验证“MBP 模式下撤单/疑似幌骗只能推断而不能确认”的降级逻辑。

### 5.2 M1–M4 开发与回测阶段推荐

- **M1–M3**：纯 **`MockMarketDataProvider`**（API 费用 `$0`）。
- **M4（历史录制、回放与评估框架）**：引入 **Databento Usage-Based 历史 `XNAS.ITCH`**（优先消耗 `$125` 免费额度，月固定费 `$0`）。
  - 理由：它是唯一无需商业实体即可合法获取高质量美股历史 `MBP-10` 与 `MBO` 的主流数据源；既能用真实市场噪音校准 M3 信号误报率，也能提前为 M7（ML 模型）确认数据质量基线。严格禁止用模拟数据替代真实数据评估任何预测准确率或收益表现。

### 5.3 后期实时运行阶段（M5+）推荐

1. **首选方案（若接受 3 只核心标的起步且有 IBKR Pro）**：**IBKR TWS API（`reqMktDepth`）**
   - 订阅 `Network A/B/C ($4.50) + NASDAQ TotalView-OpenView ($16.50) + EDS ($1.00) = $22.00/月`（如需更完整跨场所深度，可加 `NYSE ArcaBook $11.00/月` 至 `$33.00/月`）。
   - 配合 M4 建好的本地 Parquet 录制器，将每日实时深度流自行落盘积累，逐步摆脱外部历史采购成本。
   - **前提与妥协**：IBKR 仅提供 MBP 深度且不含 odd-lot，因此实时阶段的异常信号必须按 MBP 精度运行，不得声称观测到逐笔撤单。
2. **多标的扩容方案（若硬性要求同时实时监控 5–20 只美股）**：
   - 先核实老板 IBKR 账户净值/佣金是否自带 500+ 行情线（免费免去 Booster）；若不达标，**DTN IQFeed（`~$132–$155/月`，500 标的）** 反而比 **IBKR + 5 Booster（`$172+/月`）** 更便宜且并发余量巨大，但需要评估在独立 Windows 节点/虚拟机运行 IQFeed 客户端的运维成本。
   - 若老板恰好有 Moomoo 账户并接受以 NYSE ArcaBook（60 档）作为单一主要场所样本，可在核实当地实体协议与配额后将其作为低成本备选接入同一个 `MarketDataProvider` 接口。
3. **明确不推荐的路线**：
   - 不接入 Wealthsimple（无官方 API，违反条款）；
   - 不使用 Alpaca 或 Massive 充当 Level 2 数据源（无美股深度）；
   - 不在个人阶段尝试 Nasdaq TotalView 直连或 Databento 商业实时 `XNAS.ITCH`（商业实体与数千美元月费门槛完全不匹配个人只读监控定位）。

---

## 六、未解决问题（需老板确认）

以下问题依赖老板的个人账户、身份和偏好，调研无法自行替代决策：

1. **IBKR 账户现状与免费行情线额度**：老板目前是否已持有 **IBKR Pro** 账户？如持有，账户美元净值或月均佣金是否已达到自动获取 `500+` 条行情线的标准（这直接决定 5 只美股实时深度在 IBKR 上是 `$22/月` 还是 `$172/月`）？
2. **非专业（Non-Professional）身份确认**：老板是否确认符合交易所定义的个人非专业订阅者资格（未在 SEC/FINRA 等金融监管机构注册、不代表任何公司/商业实体、数据仅限个人投资研究）？
3. **实时并发标的数量底线（3 只 vs 5 只+）**：在 M5 实时上线初期，是否可以只同时监控 **3 只** 美股（恰好覆盖当前计划提及的 MSFT、TSLA、SPY，把 IBKR 月费控制在 `$22–$33/月`），还是硬性要求首日同时监控 **5 只及以上**？
4. **常驻采集进程的宿主操作系统**：实时盘口采集守护进程预计部署在 macOS、Linux 服务器还是 Windows 上？（若考虑 DTN IQFeed，Windows 客户端依赖是关键约束；IBKR IB Gateway 与 Moomoo OpenD 均原生支持 macOS/Linux）。
5. **月度 API 预算上限与精度取舍**：老板可接受的长期月度 API 预算上限是多少（例如 `$30/月` 以内、`$100/月` 以内、还是 `$200/月` 以内）？是否接受“M4/M7 研究阶段用 Databento 历史 `MBP-10`/`MBO`，M5 实时阶段用 IBKR `MBP` 并在实时端对逐笔撤单/疑似幌骗检测做能力降级”？
6. **Moomoo 账户与区域实体核验意愿**：老板是否持有或愿意使用 Moomoo 账户去实地核查所在国家实体下的 NYSE ArcaBook / Nasdaq TotalView 实时费率、OpenD 并发配额及自动化读取合规条款？
7. **个人只读自动化监控的 Non-Display 声明确认**：本项目为只读信号监控与告警、无自动下单，但在正式开通任意实时供应商（IBKR、IQFeed 或 Moomoo）前，仍需老板在供应商的官方合规问卷中如实勾选用途，确认不会触发交易所的商业 Non-Display 收费档位。
