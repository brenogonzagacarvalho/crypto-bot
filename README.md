# Crypto Bot — Powered by HKUDS AI-Trader

Este repositório foi refatorado para utilizar a arquitetura oficial do **[HKUDS/AI-Trader](https://github.com/HKUDS/AI-Trader)** como motor principal de trading autônomo com agentes LLM + MCP, plataforma de backtesting quantitativo (`quant_backtest`) e plataforma multi-agente (`ai_exchange`), preservando todo o código antigo do bot Flask/Bybit de forma isolada em [`legacy/`](./legacy/).

---

## 📁 Estrutura de Pastas

```text
crypto-bot/
├── main.py                      # Entrypoint principal do AI-Trader (agentes autônomos)
├── main_parrallel.py            # Execução paralela de múltiplos modelos LLM
├── agent/                       # Agentes (BaseAgentCrypto, BaseAgent, BaseAgentAStock, AIProviderManager)
├── agent_tools/                 # Servidores MCP + CryptoExchangeManager (Bybit V5 + PaperBroker Real-Time)
│   ├── start_mcp_services.py    # Inicializa todos os servidores MCP (Math, Search, Prices, Crypto)
│   ├── tool_crypto_exchange.py  # Integração Bybit V5 com TP/SL atômico obrigatório & precisão CCXT
│   ├── paper_broker.py          # Simulador Real-Time Paper Trading com cotações vivas da Bybit
│   ├── tool_crypto_trade.py     # MCP Tool de compra/venda cripto
│   └── tool_get_price_crypto.py # MCP Tool de preço ao vivo, OHLCV, OBI e Funding Rate
├── configs/                     # Configurações JSON (ex.: bybit_crypto_config.json, default_crypto_config.json)
├── quant_backtest/              # Plataforma gratuita de backtesting quantitativo + Dashboard Streamlit
├── ai_exchange/                 # Plataforma web multi-agente AI-Exchange (FastAPI + React/Vite)
├── prompts/                     # Prompts de sistema dos agentes (cripto, US, A-stock)
├── tools/ & utils/              # Métricas, cálculo de custos, leitura de preços e utilitários
├── data/                        # Bases históricas (cripto, ações US, A-stock)
├── scripts/                     # Scripts auxiliares do AI-Trader
├── .agents/ & .claude/          # Skills quantitativas de regime, microestrutura, risco e execução
└── legacy/                      # Código legado preservado (antigo bot Flask + estratégias Bybit)
    ├── core/
    ├── strategies/
    ├── templates/ & static/
    ├── config/ & logs/
    └── web_app.py
```

---

## 🚀 Como Usar

### 1. Instalar Dependências
```powershell
pip install -r requirements.txt
```

### 2. Configurar Variáveis de Ambiente (`.env`)
Copie `.env.example` para `.env` (se ainda não existir) e preencha:
- **Bybit:** `BYBIT_API_KEY` e `BYBIT_API_SECRET`
- **Google Gemini (Padrão):** `GEMINI_API_KEY` (gere gratuitamente no [Google AI Studio](https://aistudio.google.com/apikey)) — o agente usa automaticamente `gemini-2.5-flash` via endpoint oficial `https://generativelanguage.googleapis.com/v1beta/openai/` (também é possível habilitar `gemini-2.5-pro` em `configs/bybit_crypto_config.json`).

### 3. Executar pelo Launcher Interativo (Windows)
```powershell
.\iniciar_bot.ps1
```
Ou dê duplo clique em **`CryptoBot.bat`**.

### 4. Comandos Diretos

- **Backtest Quantitativo (Offline / Grátis — sem precisar de API Key):**
  ```powershell
  python -m quant_backtest.cli --data-source sample
  ```
- **Dashboard Web do Quant Backtest (Streamlit):**
  ```powershell
  streamlit run quant_backtest/ui/app.py
  ```
- **Executar Agente Autônomo Cripto (AI-Trader + MCP):**
  - Terminal 1 (Serviços MCP):
    ```powershell
    python agent_tools/start_mcp_services.py
    ```
  - Terminal 2 (Agente Cripto):
    ```powershell
    python main.py configs/bybit_crypto_config.json
    ```
- **Executar Plataforma Multi-Agente (`ai_exchange/`):**
  ```powershell
  cd ai_exchange
  pip install -r service/requirements.txt
  python service/server/main.py
  ```
- **Executar o Bot Legado (Opcional):**
  ```powershell
  python legacy/web_app.py
  ```
