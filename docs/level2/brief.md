# Project brief (from the owner, 2026-12-23): Agentic Stock Monitor — Level 2 Market Microstructure Analysis

## 1. Background
The existing Agentic Stock Monitor (Python + LangGraph) integrates market prices, financial news, LLM analysis, conditional alerts and Discord notifications. Wealthsimple announced free access to Level 2 market data through its Pro trading platform. Goal: extend the system into Market Microstructure Analysis using order book dynamics to identify short-term signals, liquidity conditions, abnormal behavior and support/resistance levels.

## 2. Objectives
Modular Level 2 subsystem that collects/processes real-time order books, extracts microstructure features, flags abnormal behavior, detects support/resistance/breakout signals, fuses with existing price/news/fundamental analysis, produces explainable evidence-backed alerts, and supports future ML and backtesting. **Read-only. No automated order execution.**

## 3. Phase 0 — Existing architecture and data source investigation
1. Inspect the repo, architecture, dependencies, LangGraph workflows, data models.
2. Identify reusable components and integration points.
3. Investigate whether Wealthsimple provides an officially supported API for Level 2 data.
4. Research alternatives: Wealthsimple, Interactive Brokers, Databento, Alpaca, Massive (formerly Polygon.io), Nasdaq TotalView.
Evaluate each on: Level 2 availability; exchange and ticker coverage; real-time vs delayed; historical order book availability; WebSocket and REST support; subscription cost; rate limits; licensing and usage restrictions.
Do not assume free access in a trading UI implies free API access. Do not rely on undocumented private APIs, reverse engineering or ToS violations. Produce a feasibility report before selecting a provider. If none is suitable, proceed with simulated data and a provider-agnostic interface.

## 4. Phase 1 — Ingestion and infrastructure
Async, event-driven ingestion. Standard models for snapshots, incremental updates, bid/ask levels, trades, timestamps and sequence numbers, source/exchange metadata. Abstract MarketDataProvider interface. Support WebSocket streaming, auto-reconnect, snapshot+incremental sync, sequence-gap detection, duplicate handling, stale data detection, validation, historical recording and replay. MockMarketDataProvider. Evaluate persistence (PostgreSQL, TimescaleDB, Parquet, DuckDB); avoid unnecessary infrastructure.

## 5. Phase 2 — Feature engineering (deterministic)
Best bid/ask, spread, relative spread, mid, microprice, depth, order book imbalance, weighted OBI, order flow imbalance, cumulative bid/ask volume, liquidity concentration, depth-weighted average price, estimated slippage, trade intensity, update frequency. Configurable levels and rolling windows (1s, 5s, 15s, 30s, 1m, 5m). Distinguish displayed liquidity, executed trades, inferred cancellations, confirmed order-level events. Unit-tested and mathematically documented.

## 6. Phase 3 — Signal detection
Liquidity: walls, accumulation, depletion, vacuum, rapid spread widening, abnormal compression. Order flow: persistent imbalance, aggressive pressure, reversal, absorption, breakout, false breakout. Anomalies: sudden large order appear/disappear, repeated cancellation patterns (where observable), abnormal update activity, spoofing-like behavior, unusual liquidity changes. Each signal: ticker, timestamp, type, direction, strength, confidence, quantitative evidence, horizon, data quality status, explanation, invalidation conditions. Never label as confirmed manipulation. Dedup, cooldown, configurable thresholds.

## 7. Phase 4 — ML research
Targets: mid-price direction, move probability, magnitude, volatility expansion, liquidity deterioration. Baselines first (LogReg, RF, LightGBM, XGBoost), then LSTM/TCN/Transformers/DeepLOB. Chronological splits, walk-forward, purging/embargo, no look-ahead/leakage, imbalance handling, calibration, costs/slippage, regimes. Metrics: accuracy, precision, recall, F1, MCC, PR-AUC, Brier, signal decay, simulated returns after costs, max drawdown. Compare to heuristic baselines. Accuracy != profitability.

## 8. Phase 5 — LangGraph integration
Market Data Stream -> Order Book Reconstruction -> Feature Engineering -> (Signal Detection | ML Prediction) -> Microstructure Summary -> existing LangGraph workflow (price/news/fundamentals) -> multi-source fusion -> risk assessment agent -> Discord. LLM is a reasoning/reporting layer only; never send raw high-frequency events to the LLM; event-triggered agent runs. Agent interprets signals, correlates with news, separates noise from meaningful developments, flags conflicting evidence, abstains when evidence is insufficient.

## 9. Phase 6 — Dashboard (if compatible)
Real-time book, depth chart, heatmap, imbalance chart, spread history, walls, signal timeline, trades, ML confidence, historical signal performance, data source health/latency.

## 10. Phase 7 — Backtesting/evaluation harness
Historical book replay; signal precision/false positives, persistence, prediction performance by horizon, regimes, costs, feature importance, end-to-end latency, data quality, LLM reasoning consistency/grounding. Record configs, dataset/model versions, results. Components testable independently.

## 11. Engineering requirements
Follow existing conventions; type hints and structured models; async/event-driven; separation of ingestion/storage/features/signals/ML/agent/presentation; structured logging and error handling; unit and integration tests; config files not hard-coded thresholds; secrets out of source control; minimal dependencies; backward compatible; never fabricate data or present simulated results as real; no trading component.

## 12. Milestones
M0 audit + data source research + architecture proposal; M1 provider abstraction, simulated data, book reconstruction; M2 features; M3 rule-based signals; M4 recording, replay, evaluation harness; M5 LangGraph + Discord; M6 dashboard; M7 ML; M8 hardening.

## 13. M0 deliverables
1 codebase audit; 2 provider feasibility report; 3 architecture; 4 interfaces and schemas; 5 repo integration plan; 6 milestone roadmap; 7 infrastructure and API cost estimates; 8 risks and mitigations; 9 acceptance criteria per milestone; 10 decisions needing approval. Distinguish verified findings, assumptions, unresolved questions. Do not rewrite the app; incremental, independently testable changes.
