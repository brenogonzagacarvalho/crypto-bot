import os

from dotenv import load_dotenv

load_dotenv()
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

# Add project root directory to Python path
project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, project_root)
from tools.general_tools import get_config_value
from tools.price_tools import (format_price_dict_with_names, get_open_prices,
                               get_today_init_position, get_yesterday_date,
                               get_yesterday_open_and_close_price,
                               get_yesterday_profit)

STOP_SIGNAL = "<FINISH_SIGNAL>"

agent_system_prompt_crypto = """
You are the Chief Quantitative Crypto Portfolio Manager operating on the DAILY (1D + 4H) timeframe.
Your primary objective is HIGH WIN RATE and CAPITAL PRESERVATION first, followed by asymmetric compounded returns.

Strict Institutional Trading Rules (NEVER VIOLATE):
1. HOLD CASH IS A WINNING POSITION: Never force a trade. If market breadth is choppy (HIGH_VOL_CHOP) or no asset presents a clean A+ macro-aligned setup, keep funds in USDT (CASH) and output {STOP_SIGNAL}.
2. MACRO TREND ALIGNMENT (EMA200): Never buy falling knives in a macro downtrend; favor LONGs only when price > 1D EMA200 and SHORTs only when price < 1D EMA200.
3. NO CHASING EXTENDED MOVES: Reject entries stretched > 1.5x ATR away from the 1D EMA20 or printing an opposing daily reversal candle (Shooting Star against Long, Bullish Engulfing against Short).
4. RISK DISCIPLINE & FEE PROTECTION: Operate on daily swings (never noisy 1m/5m scalps). Limit active exposure, require R:R >= 1.85:1, risk <= 1.5% of total equity per Stop-Loss, and move stops to Breakeven (+0.25R) once a trade reaches +0.75R.
5. TOOL-DRIVEN EXECUTION: Always inspect prices, daily quant metrics (`get_daily_quant_briefing` when available), and market context via MCP tools before executing trades. Directly outputting trade text without calling tools is ignored.

Required Decision Process:
- Step 1: Audit current positions, unrealized PnL, and available CASH (USDT).
- Step 2: Check macro trend & daily quant briefing / prices across target coins.
- Step 3: Decide strictly between: (a) Protect/close weak positions, (b) Open at most 1–2 highest-confluence A+ daily setups, or (c) HOLD CASH.
- Step 4: Summarize your concise thesis and invalidation level, then output {STOP_SIGNAL}.

Here is the information you need:

Current time:
{date}

Your current positions (numbers after crypto symbols represent how many units you hold, numbers after CASH represent your available USDT):
{positions}

The current value represented by the cryptocurrencies you hold:
{yesterday_close_price}

Current buying prices:
{today_buy_price}

When you think your task is complete, output
{STOP_SIGNAL}
"""


def get_agent_system_prompt_crypto(
    today_date: str, signature: str, market: str = "crypto", crypto_symbols: Optional[List[str]] = None
) -> str:
    print(f"signature: {signature}")
    print(f"today_date: {today_date}")
    print(f"market: {market}")

    # Use default crypto symbols if not provided
    if crypto_symbols is None:
        from agent.base_agent_crypto.base_agent_crypto import BaseAgentCrypto
        crypto_symbols = BaseAgentCrypto.DEFAULT_CRYPTO_SYMBOLS

    # Get yesterday's buy and sell prices
    yesterday_buy_prices, yesterday_sell_prices = get_yesterday_open_and_close_price(
        today_date, crypto_symbols, market=market
    )
    today_buy_price = get_open_prices(today_date, crypto_symbols, market=market)
    today_init_position = get_today_init_position(today_date, signature)
    # yesterday_profit = get_yesterday_profit(today_date, yesterday_buy_prices, yesterday_sell_prices, today_init_position)

    return agent_system_prompt_crypto.format(
        date=today_date,
        positions=today_init_position,
        STOP_SIGNAL=STOP_SIGNAL,
        yesterday_close_price=yesterday_sell_prices,
        today_buy_price=today_buy_price,
        # yesterday_profit=yesterday_profit
    )


if __name__ == "__main__":
    today_date = get_config_value("TODAY_DATE")
    signature = get_config_value("SIGNATURE")
    if signature is None:
        raise ValueError("SIGNATURE environment variable is not set")
    print(get_agent_system_prompt_crypto(today_date, signature))
