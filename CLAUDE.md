# AI-Trader & Bybit Quant Trading Desk — Agent Operating Rules (`AGENTS.md` / `CLAUDE.md`)

This repository is now powered by **[HKUDS/AI-Trader](https://github.com/HKUDS/AI-Trader)** at the root (autonomous LLM + MCP trading agents, `quant_backtest`, and `ai_exchange/`), with the previous Bybit Flask trading bot preserved cleanly in [`legacy/`](./legacy/).

## 1. Repository Architecture

- **Active Codebase (`HKUDS/AI-Trader` — Root):**
  - [`agent/`](./agent/) — Autonomous trading agents (`BaseAgentCrypto`, `BaseAgent`, `BaseAgent_Hour`, `BaseAgentAStock`, `AIProviderManager`).
  - [`agent_tools/`](./agent_tools/) — FastMCP tool servers (`start_mcp_services.py`, `tool_crypto_exchange.py`, `paper_broker.py`, `tool_crypto_trade.py`, `tool_get_price_crypto.py`, `tool_get_price_local.py`, `tool_math.py`, `tool_alphavantage_news.py`).
  - [`configs/`](./configs/) — Run configurations, including [`bybit_crypto_config.json`](./configs/bybit_crypto_config.json) and `default_crypto_config.json`.
  - [`quant_backtest/`](./quant_backtest/) — Zero-cost quantitative backtesting engine, CLI (`python -m quant_backtest.cli`), and Streamlit UI (`streamlit run quant_backtest/ui/app.py`).
  - [`prompts/`](./prompts/), [`tools/`](./tools/), [`utils/`](./utils/), [`data/`](./data/) — Agent prompts, performance metrics, price tools, and historical crypto/US/CN datasets.
  - [`ai_exchange/`](./ai_exchange/) — Self-hosted multi-agent paper-trading web platform (FastAPI + React/Vite).
- **Legacy Codebase ([`legacy/`](./legacy/)):**
  - Contains the original Bybit Flask dashboard and quant strategies (`legacy/core/`, `legacy/strategies/`, `legacy/web_app.py`, `legacy/templates/`, `legacy/static/`).

## 2. Installed Quantitative Skills

Whenever modifying, debugging, or creating trading strategies or agent tools, activate and follow these workspace skills:

1. [`desk-regime-analyst`](./.agents/skills/desk-regime-analyst/SKILL.md): Multi-timeframe (1h/15m/5m) market regime classification (`SQUEEZE_BREAKOUT`, `STRONG_UPTREND`, `STRONG_DOWNTREND`, `MEAN_REVERSION_RANGE`, `HIGH_VOL_CHOP`) and Confluence Scoring (-100 to +100).
2. [`microstructure-funding-scanner`](./.agents/skills/microstructure-funding-scanner/SKILL.md): L2 Order Book Imbalance (`OBI`), Perpetual Funding Rate Squeeze detection, Relative Volume (`RVOL`) whale flow, and ICT/SMC Liquidity Sweep detection.
3. [`risk-officer-guardrails`](./.agents/skills/risk-officer-guardrails/SKILL.md): Mandatory atomic Stop-Loss & Take-Profit, Volatility-Adjusted ATR Position Sizing, Small-Account Min-Lot Veto, Server-Side $+1R$ Breakeven Lock, Stepped/ATR Trailing Stops, and Daily Drawdown Circuit Breakers.
4. [`bybit-v5-execution-protocol`](./.agents/skills/bybit-v5-execution-protocol/SKILL.md): Maker-first `PostOnly` execution with smart fallback, dynamic precision formatting (`price_to_precision`, `amount_to_precision`), UTA BTC/USDT multi-collateral handling, and `privatePostV5PositionTradingStop` server-side stop syncing.
5. [`quant-strategy-lab`](./.agents/skills/quant-strategy-lab/SKILL.md): Blueprints and positive mathematical expectancy ($EV > 0$) specifications.
6. [`post-trade-journal-auditor`](./.agents/skills/post-trade-journal-auditor/SKILL.md): Post-trade CSV auditing (`Win%`, `Profit Factor`, `Expectancy`, `Max Drawdown`).

## 3. Hard Architectural Guardrails

- **Zero Naked Leveraged Positions:** Every derivative trade executed via [`agent_tools/tool_crypto_exchange.py`](./agent_tools/tool_crypto_exchange.py) (or legacy `legacy/strategies/*.py`) MUST include an atomic Stop-Loss (`stopLoss`) and Take-Profit (`takeProfit`). Never disable Stop-Loss.
- **No Classic Martingale:** Never double position size after a loss. Only Anti-Martingale scaling with realized profits or Volatility-Adjusted Fractional Kelly sizing is allowed.
- **Precision Safety:** Never use hardcoded `round(price, 2)`. Always use `exchange.price_to_precision(symbol, price)` and `exchange.amount_to_precision(symbol, amount)`.
- **Legacy Isolation:** New development MUST target the root `AI-Trader` / `quant_backtest` / `ai_exchange` architecture and must not depend on `legacy/` at runtime.
